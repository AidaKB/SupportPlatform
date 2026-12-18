import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth.hashers import PBKDF2PasswordHasher
from django.core import mail
from django.db import connections
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient, APITestCase

from .models import Distributor, Invitation, Role, User
from .services import INVITATION_USED, accept_invitation, issue_invitation, reset_tokens


class TestPasswordHasher(PBKDF2PasswordHasher):
    iterations = 100


@override_settings(PASSWORD_HASHERS=["accounts.tests.TestPasswordHasher"])
class AuthenticationTests(APITestCase):
    password = "Password1"
    new_password = "NewPassword2"

    def setUp(self):
        self.admin = User.objects.create_user(
            "admin@example.com", self.password, full_name="Admin", role=Role.FF360_ADMIN,
        )
        self.distributor = Distributor.objects.create(name="Prairie Drainage")
        self.agent = User.objects.create_user(
            "agent@example.com", self.password, full_name="Tom Hayes",
            role=Role.DISTRIBUTOR_AGENT, distributor=self.distributor,
        )

    def login(self, client=None, email=None, password=None, **extra):
        return (client or self.client).post(reverse("login"), {
            "email": email or self.agent.email, "password": password or self.password, **extra,
        })

    def invite(self, **overrides):
        self.client.force_login(self.admin)
        data = {
            "email": "new@example.com", "role": Role.DISTRIBUTOR_ADMIN,
            "full_name": "New Admin", "distributor_id": self.distributor.pk,
        }
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse("invitation-create"), data | overrides)
        self.client.logout()
        return response

    def mail_path(self, index=-1):
        return re.search(r"https?://[^/]+(/\S+)", mail.outbox[index].body).group(1)

    def setup_data(self, **overrides):
        return {
            "full_name": "New Admin", "password": self.password, "repeat_password": self.password,
        } | overrides

    def forgot(self, email):
        return self.client.post(reverse("forgot-password"), {"email": email})

    def test_invitation_binds_email_role_and_team_and_signs_in(self):
        self.assertEqual(self.invite().status_code, 201)
        path = self.mail_path()
        self.assertEqual(self.client.get(path).data["email"], "new@example.com")
        response = self.client.post(path, self.setup_data(
            email="forwarded@example.com", role=Role.FF360_ADMIN,
        ))
        self.assertEqual(response.data["redirect_to"], "/board/distributor/")
        account = self.client.get(reverse("account")).data
        self.assertEqual(account["email"], "new@example.com")
        self.assertEqual(account["role"], Role.DISTRIBUTOR_ADMIN)
        self.assertEqual(account["distributor_id"], self.distributor.pk)
        self.assertIn("Sign in instead", str(self.client.get(path).data))

    def test_owner_invitation_uses_document_email_and_distributor_admin_role(self):
        with self.captureOnCommitCallbacks(execute=True):
            issue_invitation(
                self.admin, "owner@example.com", "Owner",
                Role.DISTRIBUTOR_ADMIN, self.distributor, is_owner=True,
            )
        self.assertIn("FieldFlow360 has opened Prairie Drainage", mail.outbox[0].body)
        response = self.client.post(self.mail_path(), self.setup_data(full_name="Owner"))
        self.assertEqual(response.data["account"]["role"], Role.DISTRIBUTOR_ADMIN)

    def test_invalid_password_does_not_consume_invitation(self):
        self.invite()
        path = self.mail_path()
        for data, message in (
            (self.setup_data(repeat_password="different"), "The passwords do not match"),
            (self.setup_data(password="Abcd123", repeat_password="Abcd123"), "At least 8 characters"),
            (self.setup_data(password="Password", repeat_password="Password"), "At least 8 characters"),
            (self.setup_data(password="12345678", repeat_password="12345678"), "At least 8 characters"),
        ):
            response = self.client.post(path, data)
            self.assertEqual(response.status_code, 400)
            self.assertIn(message, str(response.data))
        self.assertFalse(User.objects.filter(email="new@example.com").exists())
        self.assertEqual(self.client.get(path).status_code, 200)

    def test_expired_invitation_resend_and_revocation(self):
        response = self.invite()
        old_path = self.mail_path()
        Invitation.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertIn("This invitation has expired", str(self.client.get(old_path).data))
        self.client.force_login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse("invitation-resend", args=[response.data["id"]]))
        self.assertEqual(response.status_code, 200)
        new_path = self.mail_path()
        self.assertEqual(self.client.get(old_path).status_code, 400)
        self.assertEqual(self.client.get(new_path).status_code, 200)
        Invitation.objects.get(pk=response.data["id"]).revoke()
        self.assertIn("This invitation has expired", str(self.client.get(new_path).data))

    def test_invitation_permissions_duplicates_and_no_signup(self):
        self.assertEqual(self.client.post("/api/auth/signup/", {}).status_code, 404)
        self.assertEqual(self.client.post(reverse("invitation-create"), {}).status_code, 403)
        self.client.force_login(self.agent)
        self.assertEqual(self.client.post(reverse("invitation-create"), {}).status_code, 403)
        self.assertEqual(self.invite(email=self.agent.email.upper()).status_code, 400)
        self.assertEqual(self.invite().status_code, 201)
        other = Distributor.objects.create(name="Other Distributor")
        self.assertEqual(self.invite(distributor_id=other.pk).status_code, 400)

    def test_distributor_admin_can_only_invite_and_resend_for_own_team(self):
        self.agent.role = Role.DISTRIBUTOR_ADMIN
        self.agent.save(update_fields=["role"])
        other = Distributor.objects.create(name="Other Distributor")
        invitation = self.invite(distributor_id=other.pk)
        self.client.force_login(self.agent)
        payload = {"email": "another@example.com", "role": Role.DISTRIBUTOR_AGENT}
        self.assertEqual(self.client.post(
            reverse("invitation-create"), payload | {"distributor_id": other.pk},
        ).status_code, 403)
        self.assertEqual(self.client.post(
            reverse("invitation-resend", args=[invitation.data["id"]]),
        ).status_code, 404)
        self.assertEqual(self.client.post(reverse("invitation-create"), payload).status_code, 201)
        self.assertEqual(Invitation.objects.get(email=payload["email"]).distributor, self.distributor)

    def test_board_next_and_external_redirect(self):
        self.assertEqual(self.login().data["redirect_to"], "/board/distributor/")
        self.assertEqual(self.login(email=self.admin.email).data["redirect_to"], "/board/fieldflow360/")
        self.assertEqual(self.login(next="/tickets/1042/").data["redirect_to"], "/tickets/1042/")
        self.assertEqual(self.login(next="//example.org").data["redirect_to"], "/board/distributor/")

    def test_login_lock_is_per_email_and_expires(self):
        for _ in range(4):
            response = self.login(password="incorrect")
            self.assertEqual(response.status_code, 401)
            self.assertEqual(str(response.data["detail"]), "Email or password is wrong.")
        self.assertEqual(self.login(password="incorrect").status_code, 429)
        self.assertEqual(self.login().status_code, 429)
        self.assertEqual(self.login(email=self.admin.email).status_code, 200)
        with patch("accounts.services.timezone.now", return_value=timezone.now() + timedelta(minutes=15)):
            self.assertEqual(self.login().status_code, 200)

    def test_successful_login_clears_failed_attempts(self):
        for _ in range(4):
            self.login(password="incorrect")
        self.assertEqual(self.login().status_code, 200)
        self.assertEqual(self.login(password="incorrect").status_code, 401)

    def test_deactivated_user_and_distributor_are_blocked(self):
        self.login()
        User.objects.filter(pk=self.agent.pk).update(is_active=False)
        self.assertEqual(self.client.get(reverse("account")).status_code, 403)
        self.assertIn("This account is no longer active", str(self.login().data))
        User.objects.filter(pk=self.agent.pk).update(is_active=True)
        self.login()
        Distributor.objects.filter(pk=self.distributor.pk).update(is_active=False)
        self.assertEqual(self.client.get(reverse("account")).status_code, 403)
        self.assertIn("Prairie Drainage is no longer active.", str(self.login().data))

    def test_idle_session_expires_and_logout_sets_offline(self):
        User.objects.filter(pk=self.agent.pk).update(presence=User.Presence.AVAILABLE)
        self.login()
        session = self.client.session
        session["portal_last_active"] = int(time.time()) - 12 * 60 * 60
        session.save()
        self.assertEqual(self.client.get(reverse("account")).status_code, 403)
        self.login()
        self.assertEqual(self.client.post(reverse("logout"), {}).status_code, 204)
        self.agent.refresh_from_db()
        self.assertEqual(self.agent.presence, User.Presence.OFFLINE)

    def test_generic_reset_request_and_one_hour_expiry(self):
        known = self.forgot(self.agent.email)
        unknown = self.forgot("unknown@example.com")
        self.assertEqual(known.data, unknown.data)
        self.assertEqual(len(mail.outbox), 1)
        path = self.mail_path()
        self.assertEqual(self.client.get(path).status_code, 200)
        future = reset_tokens._now() + timedelta(hours=1, seconds=1)
        with patch.object(reset_tokens, "_now", return_value=future):
            self.assertEqual(self.client.get(path).status_code, 400)

    def test_reset_unlocks_account_and_invalidates_other_session_and_link(self):
        other = APIClient()
        self.login(client=other)
        for _ in range(5):
            self.login(password="incorrect")
        self.forgot(self.agent.email)
        path = self.mail_path()
        payload = {"password": self.new_password, "repeat_password": self.new_password}
        self.assertEqual(self.client.post(path, payload).data["redirect_to"], "/sign-in/")
        self.assertEqual(other.get(reverse("account")).status_code, 403)
        self.assertEqual(self.client.post(path, payload).status_code, 400)
        self.assertEqual(self.login(password=self.new_password).status_code, 200)

    def test_password_change_requires_current_password(self):
        self.login()
        path = reverse("change-password")
        payload = {"password": self.new_password, "repeat_password": self.new_password}
        self.assertEqual(self.client.post(path, payload | {"current_password": "wrong"}).status_code, 400)
        self.assertEqual(self.client.post(
            path, payload | {"current_password": self.password},
        ).status_code, 204)
        self.assertEqual(self.client.get(reverse("account")).status_code, 200)

    def test_csrf_is_required_and_token_rotates_on_login(self):
        client = APIClient(enforce_csrf_checks=True)
        self.assertEqual(self.login(client=client).status_code, 403)
        token = client.get(reverse("csrf")).data["csrf_token"]
        client.credentials(HTTP_X_CSRFTOKEN=token)
        response = self.login(client=client)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(client.post(reverse("logout")).status_code, 403)
        client.credentials(HTTP_X_CSRFTOKEN=response.data["csrf_token"])
        self.assertEqual(client.post(reverse("logout")).status_code, 204)


@override_settings(PASSWORD_HASHERS=["accounts.tests.TestPasswordHasher"])
class ConcurrentInvitationTests(TransactionTestCase):
    def test_one_invitation_cannot_create_two_accounts_concurrently(self):
        admin = User.objects.create_user(
            "admin@example.com", "Password1", full_name="Admin", role=Role.FF360_ADMIN,
        )
        issue_invitation(admin, "agent@example.com", "Agent", Role.FF360_AGENT, None)
        token = re.search(r"/setup/([^/]+)/", mail.outbox[0].body).group(1)
        barrier = Barrier(2, timeout=5)

        def accept():
            try:
                barrier.wait()
                accept_invitation(token, "Agent", "Password1")
                return "accepted"
            except ValidationError as error:
                return str(error.detail[0])
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: accept(), range(2)))

        self.assertCountEqual(results, ["accepted", INVITATION_USED])
        self.assertEqual(User.objects.filter(email="agent@example.com").count(), 1)
