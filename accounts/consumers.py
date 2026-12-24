import json
from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.core.signing import BadSignature, SignatureExpired

from .help_auth import SIGNER, TOKEN_AGE
from .models import CustomerPerson, Ticket


class CustomerChat(AsyncWebsocketConsumer):
    async def connect(self):
        ticket_id = self.scope["url_route"]["kwargs"]["ticket_id"]
        person = await self.person()
        ticket = await self.customer_ticket(person, ticket_id) if person else None
        if ticket is None:
            await self.close()
            return
        self.group = f"ticket_{ticket.pk}_customer"
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        if hasattr(self, "group"):
            await self.channel_layer.group_discard(self.group, self.channel_name)

    async def chat_event(self, event):
        await self.send(text_data=json.dumps(event["payload"]))

    async def person(self):
        query = parse_qs(self.scope.get("query_string", b"").decode())
        token = (query.get("help_token") or [""])[0]
        if not token:
            return None
        try:
            person_id = SIGNER.unsign(token, max_age=TOKEN_AGE)
        except (BadSignature, SignatureExpired):
            return None
        return await self.load_person(person_id)

    @database_sync_to_async
    def load_person(self, person_id):
        return CustomerPerson.objects.filter(
            pk=person_id, is_active=True, organization__is_listed=True,
        ).first()

    @database_sync_to_async
    def customer_ticket(self, person, ticket_id):
        return Ticket.objects.filter(pk=ticket_id, person=person).first()


class AgentChat(AsyncWebsocketConsumer):
    async def connect(self):
        user = self.scope.get("user")
        ticket_id = self.scope["url_route"]["kwargs"]["ticket_id"]
        if user is None or not user.is_authenticated:
            await self.close()
            return
        ticket = await self.agent_ticket(user, ticket_id)
        if ticket is None:
            await self.close()
            return
        self.group = f"ticket_{ticket.pk}_agent"
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        if hasattr(self, "group"):
            await self.channel_layer.group_discard(self.group, self.channel_name)

    async def chat_event(self, event):
        await self.send(text_data=json.dumps(event["payload"]))

    @database_sync_to_async
    def agent_ticket(self, user, ticket_id):
        return Ticket.visible_to(user).filter(pk=ticket_id).first()


class BoardChat(AsyncWebsocketConsumer):
    async def connect(self):
        user = self.scope.get("user")
        if user is None or not user.is_authenticated:
            await self.close()
            return
        self.group = f"board_distributor_{user.distributor_id}" if user.distributor_id else "board_ff360"
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        if hasattr(self, "group"):
            await self.channel_layer.group_discard(self.group, self.channel_name)

    async def chat_event(self, event):
        await self.send(text_data=json.dumps(event["payload"]))


class PortalChat(AsyncWebsocketConsumer):
    async def connect(self):
        user = self.scope.get("user")
        if user is None or not user.is_authenticated:
            await self.close()
            return
        self.group = f"portal_{user.pk}"
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        if hasattr(self, "group"):
            await self.channel_layer.group_discard(self.group, self.channel_name)

    async def chat_event(self, event):
        await self.send(text_data=json.dumps(event["payload"]))
