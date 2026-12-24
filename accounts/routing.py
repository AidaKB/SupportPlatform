from django.urls import path

from . import consumers

websocket_urlpatterns = [
    path("ws/help/conversations/<int:ticket_id>/", consumers.CustomerChat.as_asgi()),
    path("ws/tickets/<int:ticket_id>/", consumers.AgentChat.as_asgi()),
    path("ws/board/", consumers.BoardChat.as_asgi()),
    path("ws/portal/", consumers.PortalChat.as_asgi()),
]
