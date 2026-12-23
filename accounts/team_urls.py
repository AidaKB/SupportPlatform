from django.urls import path

from . import customer_views
from . import help_views
from . import hours_views
from . import ticket_views
from . import team_views as views

urlpatterns = [
    path("distributors/", views.DistributorList.as_view(), name="distributors"),
    path("distributors/<int:distributor_id>/", views.DistributorDetails.as_view(), name="distributor-details"),
    path("distributors/<int:distributor_id>/status/", views.DistributorStatus.as_view(), name="distributor-status"),
    path("distributors/<int:distributor_id>/tickets/", views.DistributorTickets.as_view(), name="distributor-tickets"),
    path("hours/", hours_views.HoursView.as_view(), name="hours"),
    path("hours/copy/", hours_views.HoursCopyView.as_view(), name="hours-copy"),
    path("hours/closed-days/", hours_views.ClosedDayList.as_view(), name="hours-closed-days"),
    path("hours/closed-days/<int:pk>/", hours_views.ClosedDayDetail.as_view(), name="hours-closed-day"),
    path("fieldflow360/hours/", hours_views.FieldFlow360HoursView.as_view(), name="ff360-hours"),
    path("fieldflow360/hours/copy/", hours_views.FieldFlow360HoursCopyView.as_view(), name="ff360-hours-copy"),
    path("fieldflow360/hours/closed-days/", hours_views.FieldFlow360ClosedDayList.as_view(), name="ff360-closed-days"),
    path("fieldflow360/hours/closed-days/<int:pk>/", hours_views.FieldFlow360ClosedDayDetail.as_view(), name="ff360-closed-day"),
    path("distributors/<int:distributor_id>/hours/", hours_views.DistributorHoursView.as_view(), name="distributor-hours"),
    path("distributors/<int:distributor_id>/hours/copy/", hours_views.DistributorHoursCopyView.as_view(), name="distributor-hours-copy"),
    path("distributors/<int:distributor_id>/hours/closed-days/", hours_views.DistributorClosedDayList.as_view(), name="distributor-closed-days"),
    path("distributors/<int:distributor_id>/hours/closed-days/<int:pk>/", hours_views.DistributorClosedDayDetail.as_view(), name="distributor-closed-day"),
    path("customers/", customer_views.CustomerList.as_view(), name="customers"),
    path("customers/assign/", customer_views.CustomerAssignMany.as_view(), name="customers-assign"),
    path("customers/<int:customer_id>/", customer_views.CustomerDetails.as_view(), name="customer-details"),
    path("help/fallback/", help_views.HelpFallback.as_view(), name="help-fallback"),
    path("help/", help_views.HelpBootstrap.as_view(), name="help"),
    path("help/how/", help_views.HelpHow.as_view(), name="help-how"),
    path("help/default/", help_views.HelpDefault.as_view(), name="help-default"),
    path("help/time-zone/", help_views.HelpTimeZone.as_view(), name="help-time-zone"),
    path("help/conversations/", help_views.HelpConversationList.as_view(), name="help-conversations"),
    path("help/conversations/<int:ticket_id>/", help_views.HelpConversationDetail.as_view(), name="help-conversation"),
    path("help/debug/people/", help_views.HelpPersonSeed.as_view(), name="help-debug-people"),
    path("help/debug/session/", help_views.HelpSessionSeed.as_view(), name="help-debug-session"),
    path("help/debug/tickets/", help_views.HelpTicketSeed.as_view(), name="help-debug-tickets"),
    path("help/conversations/<int:ticket_id>/messages/", ticket_views.HelpChatMessage.as_view(), name="help-chat-message"),
    path("help/conversations/<int:ticket_id>/rating/", ticket_views.HelpChatRating.as_view(), name="help-chat-rating"),
    path("help/conversations/<int:ticket_id>/popup/", ticket_views.HelpChatPopup.as_view(), name="help-chat-popup"),
    path("help/files/<int:file_id>/", ticket_views.HelpFileDownload.as_view(), name="help-file"),
    path("tickets/<int:ticket_id>/", ticket_views.TicketDetail.as_view(), name="ticket-detail"),
    path("tickets/<int:ticket_id>/messages/", ticket_views.TicketMessage.as_view(), name="ticket-message"),
    path("tickets/files/<int:file_id>/", ticket_views.TicketFileDownload.as_view(), name="ticket-file"),
    path("tickets/debug/email/", ticket_views.TicketEmailDebug.as_view(), name="ticket-debug-email"),
    path("saved-replies/", ticket_views.SavedReplyList.as_view(), name="saved-replies"),
]

for prefix, name in [("team/", "team"), ("distributors/<int:distributor_id>/team/", "distributor-team")]:
    urlpatterns.append(path(prefix, views.TeamList.as_view(), name=name))
    for kind in ("members", "invitations"):
        urlpatterns.append(path(prefix + kind + "/<int:pk>/", views.TeamMember.as_view(),
                                {"kind": kind}, name=f"{name}-{kind}"))
