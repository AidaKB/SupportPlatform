from asgiref.sync import async_to_sync, sync_to_async
from channels.testing import WebsocketCommunicator
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from support.asgi import application

from .help_auth import TOKEN_HEADER, issue_help_token
from .models import CustomerOrganization, CustomerPerson, Distributor, FieldFlow360Hours, Role, User


@override_settings(PASSWORD_HASHERS=["accounts.tests.TestPasswordHasher"])
class LiveChatTests(TransactionTestCase):
    def setUp(self):
        self.company = Distributor.objects.create(name="Prairie", time_zone="America/Chicago")
        self.tom = User.objects.create_user(
            "tom@example.test", "TestPassword2", full_name="Tom Hayes",
            role=Role.DISTRIBUTOR_AGENT, distributor=self.company,
        )
        FieldFlow360Hours.load()
        org = CustomerOrganization.objects.create(
            external_id="org-1", name="Keller Farms Drainage", distributor=self.company, products=["cms"],
        )
        self.sam = CustomerPerson.objects.create(
            organization=org, external_id="sam", name="Sam Keller", email="sam@keller.test",
        )
        self.token = issue_help_token(self.sam)

    def test_agent_reply_reaches_customer_socket(self):
        client = APIClient()
        created = client.post(
            reverse("help-conversations"),
            {"side": "distributor", "body": "Need help"},
            format="json",
            **{f"HTTP_{TOKEN_HEADER.upper().replace('-', '_')}": self.token},
        )
        self.assertEqual(created.status_code, 201, created.data)
        ticket_id = created.data["id"]
        client.force_login(self.tom)

        async def receive_reply():
            communicator = WebsocketCommunicator(
                application, f"/ws/help/conversations/{ticket_id}/?help_token={self.token}",
            )
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            reply = await sync_to_async(client.post)(
                reverse("ticket-message", args=[ticket_id]),
                {"body": "We can look today"},
                format="json",
            )
            self.assertEqual(reply.status_code, 201, reply.data)
            bodies = []
            for _ in range(3):
                event = await communicator.receive_json_from(timeout=2)
                bodies.append(event["body"])
                if event["body"] == "We can look today":
                    break
            await communicator.disconnect()
            return bodies

        bodies = async_to_sync(receive_reply)()
        self.assertIn("We can look today", bodies)
