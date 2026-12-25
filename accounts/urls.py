from django.urls import path

from . import meeting_views
from . import views

urlpatterns = [
    path("csrf/", views.CSRFView.as_view(), name="csrf"),
    path("login/", views.LoginView.as_view(), name="login"),
    path("logout/", views.LogoutView.as_view(), name="logout"),
    path("me/", views.AccountView.as_view(), name="account"),
    path("presence/", views.PresenceView.as_view(), name="presence"),
    path("heartbeat/", views.HeartbeatView.as_view(), name="heartbeat"),
    path("meetings/", meeting_views.MeetingSettings.as_view(), name="auth-meetings"),
    path("invitations/", views.CreateInvitationView.as_view(), name="invitation-create"),
    path("invitations/<int:pk>/resend/", views.ResendInvitationView.as_view(), name="invitation-resend"),
    path("setup/<str:token>/", views.SetupInvitationView.as_view(), name="invitation-setup"),
    path("password/forgot/", views.ForgotPasswordView.as_view(), name="forgot-password"),
    path("password/reset/<int:pk>/<str:token>/", views.ResetPasswordView.as_view(), name="reset-password"),
    path("password/change/", views.ChangePasswordView.as_view(), name="change-password"),
]
