from django.urls import path

from . import customer_views
from . import help_views
from . import hours_views
from . import board_views
from . import call_views
from . import ticket_views
from . import phone_views
from . import meeting_views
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
    path("help/call/", call_views.HelpCallScreen.as_view(), name="help-call"),
    path("help/call-now/", call_views.HelpCallNow.as_view(), name="help-call-now"),
    path("help/call-me-back/", call_views.HelpCallback.as_view(), name="help-call-back"),
    path("help/meetings/", meeting_views.HelpMeetingTimes.as_view(), name="help-meetings"),
    path("help/meetings/book/", meeting_views.HelpMeetingBook.as_view(), name="help-meeting-book"),
    path("help/conversations/", help_views.HelpConversationList.as_view(), name="help-conversations"),
    path("help/conversations/<int:ticket_id>/", help_views.HelpConversationDetail.as_view(), name="help-conversation"),
    path("help/debug/people/", help_views.HelpPersonSeed.as_view(), name="help-debug-people"),
    path("help/debug/session/", help_views.HelpSessionSeed.as_view(), name="help-debug-session"),
    path("help/debug/tickets/", help_views.HelpTicketSeed.as_view(), name="help-debug-tickets"),
    path("help/conversations/<int:ticket_id>/messages/", ticket_views.HelpChatMessage.as_view(), name="help-chat-message"),
    path("help/conversations/<int:ticket_id>/rating/", ticket_views.HelpChatRating.as_view(), name="help-chat-rating"),
    path("help/conversations/<int:ticket_id>/popup/", ticket_views.HelpChatPopup.as_view(), name="help-chat-popup"),
    path("help/conversations/<int:ticket_id>/ff360/", board_views.HelpTransfer.as_view(), name="help-ff360"),
    path("help/files/<int:file_id>/", ticket_views.HelpFileDownload.as_view(), name="help-file"),
    path("tickets/<int:ticket_id>/", ticket_views.TicketDetail.as_view(), name="ticket-detail"),
    path("tickets/<int:ticket_id>/messages/", ticket_views.TicketMessage.as_view(), name="ticket-message"),
    path("tickets/<int:ticket_id>/transfer/", board_views.TicketTransfer.as_view(), name="ticket-transfer"),
    path("tickets/<int:ticket_id>/dial/", call_views.TicketDial.as_view(), name="ticket-dial"),
    path("calls/", call_views.CallList.as_view(), name="calls"),
    path("calls/<int:call_id>/", call_views.CallDetail.as_view(), name="call-detail"),
    path("fieldflow360/phone/", call_views.FieldFlow360Phone.as_view(), name="ff360-phone"),
    path("fieldflow360/phone/connect/", call_views.FieldFlow360PhoneConnect.as_view(), name="ff360-phone-connect"),
    path("fieldflow360/phone/disconnect/", call_views.FieldFlow360PhoneDisconnect.as_view(), name="ff360-phone-disconnect"),
    path("distributors/<int:distributor_id>/phone/", call_views.DistributorPhone.as_view(), name="distributor-phone"),
    path("board/", board_views.BoardView.as_view(), name="board"),
    path("board/list/", board_views.BoardListView.as_view(), name="board-list"),
    path("board/export/", board_views.BoardExportView.as_view(), name="board-export"),
    path("notifications/", board_views.NotificationList.as_view(), name="notifications"),
    path("notifications/<int:pk>/read/", board_views.NotificationRead.as_view(), name="notification-read"),
    path("tickets/files/<int:file_id>/", ticket_views.TicketFileDownload.as_view(), name="ticket-file"),
    path("tickets/debug/email/", ticket_views.TicketEmailDebug.as_view(), name="ticket-debug-email"),
    path("saved-replies/", ticket_views.SavedReplyList.as_view(), name="saved-replies"),
    path("fieldflow360/phone/desk/", phone_views.PhoneDesk.as_view(), name="ff360-phone-desk"),
    path("fieldflow360/calls/live/", phone_views.LiveCalls.as_view(), name="ff360-calls-live"),
    path("fieldflow360/calls/outbound/", phone_views.OutboundCall.as_view(), name="ff360-call-out"),
    path("fieldflow360/calls/<int:call_id>/answer/", phone_views.AnswerCall.as_view(), name="ff360-call-answer"),
    path("fieldflow360/calls/<int:call_id>/decline/", phone_views.DeclineCall.as_view(), name="ff360-call-decline"),
    path("fieldflow360/calls/<int:call_id>/end/", phone_views.EndCall.as_view(), name="ff360-call-end"),
    path("fieldflow360/calls/<int:call_id>/result/", phone_views.CallResult.as_view(), name="ff360-call-result"),
    path("fieldflow360/calls/debug/incoming/", phone_views.DebugIncoming.as_view(), name="ff360-call-debug"),
    path("unmatched-calls/", phone_views.UnmatchedList.as_view(), name="unmatched-calls"),
    path("unmatched-calls/<int:call_id>/link/", phone_views.UnmatchedLink.as_view(), name="unmatched-call-link"),
    path("meetings/settings/", meeting_views.MeetingSettings.as_view(), name="meeting-settings"),
    path("meetings/calendar/connect/", meeting_views.CalendarConnect.as_view(), name="calendar-connect"),
    path("meetings/calendar/google/callback/", meeting_views.GoogleCalendarCallback.as_view(), name="google-calendar-callback"),
    path("meetings/calendar/outlook/callback/", meeting_views.OutlookCalendarCallback.as_view(), name="outlook-calendar-callback"),
    path("meetings/calendar/disconnect/", meeting_views.CalendarDisconnect.as_view(), name="calendar-disconnect"),
    path("meetings/calendar/debug/busy/", meeting_views.CalendarBusyWrite.as_view(), name="calendar-debug-busy"),
    path("meetings/calendar/debug/disconnect/", meeting_views.CalendarDrop.as_view(), name="calendar-debug-drop"),
]

for prefix, name in [("team/", "team"), ("distributors/<int:distributor_id>/team/", "distributor-team")]:
    urlpatterns.append(path(prefix, views.TeamList.as_view(), name=name))
    for kind in ("members", "invitations"):
        urlpatterns.append(path(prefix + kind + "/<int:pk>/", views.TeamMember.as_view(),
                                {"kind": kind}, name=f"{name}-{kind}"))
