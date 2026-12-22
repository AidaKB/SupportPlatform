from django.core.signing import BadSignature, SignatureExpired, TimestampSigner
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied

from .models import CustomerPerson

SIGNER = TimestampSigner(salt="ff360-help")
TOKEN_AGE = 12 * 60 * 60
TOKEN_HEADER = "X-Help-Token"


def issue_help_token(person):
    return SIGNER.sign(str(person.pk))


def person_from_request(request):
    token = request.headers.get(TOKEN_HEADER) or request.query_params.get("help_token")
    if not token:
        raise AuthenticationFailed("Open Help from the signed-in CMS or Tile Design session.")
    try:
        person_id = SIGNER.unsign(token, max_age=TOKEN_AGE)
    except SignatureExpired as error:
        raise AuthenticationFailed("This Help session has expired.") from error
    except BadSignature as error:
        raise AuthenticationFailed("This Help session is not valid.") from error
    person = CustomerPerson.objects.select_related("organization", "organization__distributor").filter(
        pk=person_id, is_active=True, organization__is_listed=True,
    ).first()
    if person is None:
        raise PermissionDenied("This Help session is not valid.")
    return person
