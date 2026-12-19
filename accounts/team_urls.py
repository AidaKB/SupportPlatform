from django.urls import path

from . import team_views as views

urlpatterns = [
    path("distributors/", views.DistributorList.as_view(), name="distributors"),
    path("distributors/<int:distributor_id>/", views.DistributorDetails.as_view(), name="distributor-details"),
    path("distributors/<int:distributor_id>/status/", views.DistributorStatus.as_view(), name="distributor-status"),
    path("distributors/<int:distributor_id>/tickets/", views.DistributorTickets.as_view(), name="distributor-tickets"),
]

for prefix, name in [("team/", "team"), ("distributors/<int:distributor_id>/team/", "distributor-team")]:
    urlpatterns.append(path(prefix, views.TeamList.as_view(), name=name))
    for kind in ("members", "invitations"):
        urlpatterns.append(path(prefix + kind + "/<int:pk>/", views.TeamMember.as_view(),
                                {"kind": kind}, name=f"{name}-{kind}"))
