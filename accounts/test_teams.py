from django.core import mail
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from .models import Distributor, Invitation, Role, Ticket, User, standard_hours


@override_settings(PASSWORD_HASHERS=["accounts.tests.TestPasswordHasher"])
class TeamTests(APITestCase):
    def setUp(self):
        self.company = Distributor.objects.create(name="Prairie")
        self.other = Distributor.objects.create(name="Other")
        self.root = self.user("root", Role.FF360_ADMIN)
        self.admin = self.user("owner", Role.DISTRIBUTOR_ADMIN, self.company)
        self.agent = self.user("agent", Role.DISTRIBUTOR_AGENT, self.company)
        self.ff_agent = self.user("staff", Role.FF360_AGENT)
        self.client.force_login(self.root)

    def user(self, name, role, distributor=None):
        return User.objects.create_user(name + "@example.test", "TestPassword2",
                                       full_name=name, role=role, distributor=distributor)

    def create_data(self):
        return dict(name="North", time_zone="America/Chicago", owner_full_name="First Owner",
                    owner_email="first@example.test")

    def test_create_invite_accept_and_list(self):
        with self.captureOnCommitCallbacks(execute=True):
            result = self.client.post(reverse("distributors"), self.create_data(), format="json")
        self.assertEqual(result.status_code, 201, result.data)
        self.assertEqual(result.data["opening_hours"], standard_hours())
        self.assertEqual(result.data["owner_email"], "first@example.test")
        self.assertEqual(result.data["open_tickets"], 0)
        self.assertEqual(result.data["agents"], 0)
        self.assertEqual(result.data["invited"], 1)
        team = reverse("distributor-team", args=[result.data["id"]])
        row, = self.client.get(team).data
        self.assertEqual(row["status"], "invited")
        token = mail.outbox[-1].body.split("/setup/")[1].split("/")[0]
        self.client.post(reverse("invitation-setup", args=[token]), dict(
            full_name="First Owner", password="TestPassword2", repeat_password="TestPassword2"))
        row, = self.client.get(reverse("team")).data
        self.assertEqual(row["role"], Role.DISTRIBUTOR_ADMIN)
        self.assertEqual(row["status"], "active")
        self.assertFalse(row["can_be_booked"])

    def test_creation_errors_rollback(self):
        for changes in ({"owner_email": self.admin.email}, {"name": self.company.name},
                        {"time_zone": "Invalid/Zone"}, {"opening_hours": {"mon": []}}):
            response = self.client.post(reverse("distributors"), self.create_data() | changes, format="json")
            self.assertEqual(response.status_code, 400)
        self.assertEqual(Distributor.objects.count(), 2)
        self.assertFalse(Invitation.objects.exists())

    def test_cross_team_and_agent_permissions(self):
        self.client.force_login(self.agent)
        self.assertEqual(self.client.get(reverse("team")).status_code, 200)
        self.assertEqual(self.client.patch(reverse("team-members", args=[self.admin.pk]),
                                          {"is_active": False}).status_code, 403)
        for actor in [self.admin, self.agent, self.ff_agent]:
            self.client.force_login(actor)
            self.assertEqual(self.client.get(reverse("distributors")).status_code, 403)
            self.assertEqual(self.client.get(reverse("distributor-team", args=[self.other.pk])).status_code, 403)
            self.assertEqual(self.client.get(reverse("distributor-tickets", args=[self.other.pk])).status_code, 403)

    def test_last_admin_and_role_change(self):
        self.client.force_login(self.admin)
        url = reverse("team-members", args=[self.admin.pk])
        for data in ({"is_active": False}, {"role": Role.DISTRIBUTOR_AGENT}):
            self.assertEqual(self.client.patch(url, data, format="json").status_code, 400)
        self.assertEqual(self.client.patch(reverse("team-members", args=[self.agent.pk]),
                                          {"role": Role.DISTRIBUTOR_ADMIN}).status_code, 200)
        self.assertEqual(self.client.patch(url, {"role": Role.DISTRIBUTOR_AGENT}).status_code, 200)
        self.assertEqual(self.client.patch(url, {"role": Role.DISTRIBUTOR_ADMIN}).status_code, 403)

    def test_disable_and_reactivate_distributor(self):
        open_ticket = Ticket.objects.create(owner=self.company, origin=self.company, assignee=self.agent)
        past = Ticket.objects.create(owner=self.company, origin=self.company, status=Ticket.Status.CLOSED)
        other = Ticket.objects.create(owner=self.other, origin=self.other)
        url = reverse("distributor-status", args=[self.company.pk])
        self.assertEqual(self.client.patch(url, {"is_active": False}, format="json").status_code, 204)
        self.assertEqual(self.client.patch(url, {"is_active": True}, format="json").status_code, 204)
        for ticket in (open_ticket, past):
            ticket.refresh_from_db()
            self.assertIsNone(ticket.owner_id)
            self.assertIsNone(ticket.assignee_id)
            self.assertIsNotNone(ticket.transferred_at)
            self.assertEqual(ticket.origin_id, self.company.pk)
        self.assertEqual(past.status, Ticket.Status.CLOSED)
        self.assertEqual(list(Ticket.visible_to(self.ff_agent).order_by("pk")), [open_ticket, past])
        other.refresh_from_db()
        self.assertEqual(other.owner_id, self.other.pk)

    def test_deactivation_releases_tickets_and_allows_new_team_invitation(self):
        ticket = Ticket.objects.create(owner=self.company, origin=self.company,
                                       assignee=self.agent, status=Ticket.Status.OPEN)
        url = reverse("distributor-team-members", args=[self.company.pk, self.agent.pk])
        self.assertEqual(self.client.patch(url, {"is_active": False}, format="json").status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, Ticket.Status.NEW)
        self.assertIsNone(ticket.assignee_id)
        with self.captureOnCommitCallbacks(execute=True):
            result = self.client.post(reverse("invitation-create"), dict(
                email=self.agent.email, role=Role.DISTRIBUTOR_AGENT, distributor_id=self.other.pk))
        self.assertEqual(result.status_code, 201, result.data)
        token = mail.outbox[-1].body.split("/setup/")[1].split("/")[0]
        self.assertEqual(self.client.post(reverse("invitation-setup", args=[token]), dict(
            full_name="Agent", password="NewPassword2", repeat_password="NewPassword2")).status_code, 200)
        self.agent.refresh_from_db()
        self.assertEqual(self.agent.distributor_id, self.other.pk)

    def test_revoked_invitation_and_resend_list(self):
        response = self.client.post(reverse("invitation-create"), dict(
            email="new@example.test", role=Role.FF360_AGENT, booking_enabled=True))
        first = response.data["id"]
        second = self.client.post(reverse("invitation-resend", args=[first])).data["id"]
        invitations = [r for r in self.client.get(reverse("team")).data if r["kind"] == "invitation"]
        self.assertEqual([r["id"] for r in invitations], [second])
        self.assertTrue(invitations[0]["booking_enabled"])
        self.assertFalse(invitations[0]["can_be_booked"])
        result = self.client.patch(reverse("team-invitations", args=[second]), {"is_active": False},
                                   format="json")
        self.assertEqual(result.data["status"], "deactivated")
        self.assertEqual(self.client.post(reverse("invitation-resend", args=[second])).status_code, 400)
