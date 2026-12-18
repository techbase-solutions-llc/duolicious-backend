from typing import (
    Any,
    ClassVar,
    DefaultDict,
    Dict,
    List,
    Optional,
    Annotated,
    Literal,
    Union,
)
from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    RootModel,
    field_validator,
    model_validator,
    ValidationError,
    TypeAdapter,
)
from datetime import datetime, date
from dateutil.relativedelta import relativedelta
from PIL import Image
from pillow_heif import register_heif_opener
import constants
import io
import base64
from duoaudio import transcode_and_trim_audio_from_base64
import traceback
import antiabuse.antirude.displayname
import antiabuse.antirude.education
import antiabuse.antirude.occupation
import antiabuse.antirude.profile
import antiabuse.bannedphoto
from antiabuse.antispam.urldetector import has_url
from antiabuse.antispam.phonenumberdetector import detect_phone_numbers
from antiabuse.antispam.solicitation import has_solicitation
from util import human_readable_size_metric
from duohash import md5

register_heif_opener()

CLUB_PATTERN = r"""^[a-zA-Z0-9/#'"_-]+( [a-zA-Z0-9/#'"_-]+)*$"""
CLUB_MAX_LEN = 42

HEX_COLOR_PATTERN = r"^#[0-9a-fA-F]{6}$"

MIN_NAME_LEN = 1
MAX_NAME_LEN = 64

MIN_ABOUT_LEN = 0
MAX_ABOUT_LEN = 10000

MAX_IMAGE_DIM = 5000
MIN_IMAGE_DIM = 50

MAX_GIF_DIM = 800
MIN_GIF_DIM = 10

MIN_PHOTO_POSITION = 1
MAX_PHOTO_POSITION = 7


def validate_gif_dimensions(larger_dim: int, smaller_dim: int):
    if larger_dim > MAX_GIF_DIM:
        raise ValueError(
                f'Image must be less than '
                f'{MAX_GIF_DIM}x{MAX_GIF_DIM} '
                'pixels')

    if smaller_dim < MIN_GIF_DIM:
        raise ValueError(
                f'Image must be greater than '
                f'{MIN_GIF_DIM}x{MIN_GIF_DIM} '
                'pixels')


def validate_image_dimensions(larger_dim: int, smaller_dim: int):
    if larger_dim > MAX_IMAGE_DIM:
        raise ValueError(
                f'Image must be less than '
                f'{MAX_IMAGE_DIM}x{MAX_IMAGE_DIM} '
                'pixels')

    if smaller_dim < MIN_IMAGE_DIM:
        raise ValueError(
                f'Image must be greater than '
                f'{MIN_IMAGE_DIM}x{MIN_IMAGE_DIM} '
                'pixels')


class ClubItem(BaseModel):
    name: str
    count_members: int
    search_preference: Optional[bool]


class Base64AudioFile(BaseModel):
    base64: str
    transcoded: bytes
    bytes: bytes

    @model_validator(mode='before')
    def convert_base64(cls, values):
        # Avoid performing transcoding a second time
        if 'base64' in values and 'bytes' in values and 'transcoded' in values:
            return values

        response = transcode_and_trim_audio_from_base64(values['base64'])

        if isinstance(response, ValueError):
            raise response

        decoded_bytes, transcoded = response

        values['bytes'] = decoded_bytes
        values['transcoded'] = transcoded

        return values

    class Config:
        arbitrary_types_allowed = True

# Even though this class has a very generic name, it's used exclusively for
# uploading photos
class Base64File(BaseModel):
    position: int = Field(ge=MIN_PHOTO_POSITION, le=MAX_PHOTO_POSITION)
    base64: str
    bytes: bytes
    image: Image.Image
    top: int
    left: int
    md5_hash: str

    @model_validator(mode='before')
    def convert_base64(cls, values):
        try:
            base64_value = values['base64'].split(',')[-1]
        except:
            raise ValueError('Field base64 must be a valid base64 string')

        try:
            decoded_bytes = base64.b64decode(base64_value)
        except base64.binascii.Error as e:
            raise ValueError(f'Field base64 must be a valid base64 string')

        if len(decoded_bytes) > constants.MAX_IMAGE_BYTES:
            raise ValueError(
                f'File must be smaller than '
                f'{human_readable_size_metric(constants.MAX_IMAGE_BYTES)}')

        try:
            image = Image.open(io.BytesIO(decoded_bytes))
        except:
            raise ValueError(f'Base64 string is valid but is not an image')

        try:
            image.load()
        except:
            raise ValueError(f'Image invalid')

        md5_hash = md5(base64_value)
        if antiabuse.bannedphoto.is_banned_photo(md5_hash):
            raise ValueError("That pic breaks the rules 🙈")

        width, height = image.size

        larger_dim = max(width, height)
        smaller_dim = min(width, height)

        if image.format == 'GIF':
            validate_gif_dimensions(larger_dim, smaller_dim)
        else:
            validate_image_dimensions(larger_dim, smaller_dim)

        values['image'] = image
        values['bytes'] = decoded_bytes
        values['md5_hash'] = md5_hash

        return values

    class Config:
        arbitrary_types_allowed = True


class PhotoAssignments(RootModel[Dict[int, int]]):
    @field_validator("root")
    @classmethod
    def validate_root(cls, root: Dict[int, int]) -> Dict[int, int]:
        values = list(root.values())

        if len(values) != len(set(values)):
            raise ValueError('Many photos were assigned to one position')

        for k, v in root.items():
            # Validate that both keys and values are within the allowed range
            if not (MIN_PHOTO_POSITION <= k <= MAX_PHOTO_POSITION):
                raise ValueError('Invalid photo position')
            if not (MIN_PHOTO_POSITION <= v <= MAX_PHOTO_POSITION):
                raise ValueError('Invalid photo position')

            if k == v:
                raise ValueError("Item can't be assigned to itself")

        if not root:
            raise ValueError('Must have at least one assignment')

        return root

    def dict(self, *args, **kwargs) -> Dict[int, int]:  # type: ignore[override]
        """Return the underlying mapping directly, not wrapped in a root key.

        This preserves the behaviour relied upon by callers such as
        `patch_profile_info`, which expect a plain `Dict[int, int]`.
        """
        data = super().dict(*args, **kwargs)
        # Support both Pydantic v1 (`__root__`) and v2 (`root`) styles.
        if 'root' in data:
            return data['root']
        if '__root__' in data:
            return data['__root__']
        # Fallback – should not normally happen, but keeps a sensible type.
        return data  # type: ignore[return-value]


class Theme(BaseModel):
    title_color: str = Field(pattern=HEX_COLOR_PATTERN)
    body_color: str = Field(pattern=HEX_COLOR_PATTERN)
    background_color: str = Field(pattern=HEX_COLOR_PATTERN)


class SessionInfo(BaseModel):
    email: str
    session_token_hash: str
    person_id: Optional[int]
    person_uuid: Optional[str]
    onboarded: bool
    signed_in: bool
    pending_club_name: Optional[str]

    @model_validator(mode='before')
    def set_onboarded(cls, values):
        values['onboarded'] = values.get('person_id') is not None
        return values


class PostAnswer(BaseModel):
    question_id: int
    answer: Optional[bool]
    public: bool


class DeleteAnswer(BaseModel):
    question_id: int


class PostRequestOtp(BaseModel):
    email: EmailStr
    pending_club_name: Optional[str] = Field(
        default=None,
        pattern=CLUB_PATTERN,
        min_length=1,
        max_length=CLUB_MAX_LEN,
    )
    # Honeypot: real users never fill `website`. The handler silently drops
    # requests that do (matches the /feedback pattern).
    website: Optional[str] = Field(default=None, max_length=256)
    # Optional Cloudflare Turnstile token. Validated server-side only when
    # TURNSTILE_SECRET_KEY is configured; otherwise ignored (zero-config
    # rollout — flip the env var to activate without code changes).
    turnstile_token: Optional[str] = Field(default=None, max_length=4096)
    # The signed page stamp from GET /signup-stamp (TEC-1848). Checked only
    # for an address with no account; see service/signupguard. Any shape is
    # accepted here so a bad one is refused quietly, never with a 400.
    signup_stamp: Optional[str] = Field(default=None, max_length=256)
    # Referral code from /i/<code> landing route, surfaced in
    # localStorage and forwarded by the FE on every public POST that
    # might create a new account. Crockford base32, 7 chars, optional.
    # See docs/superpowers/specs/2026-06-05-beta-referrals-design.md.
    inviter_code: Optional[str] = Field(
        default=None,
        min_length=7,
        max_length=7,
        pattern=r"^[0-9A-HJKM-NP-TV-Z]+$",  # Crockford: no I/L/O/U
    )

    @field_validator('email', mode='before')
    def validate_email(cls, value):
        return EmailStr._validate(value.lower().strip())

    @field_validator('pending_club_name', mode='before')
    def validate_pending_club_name(cls, value):
        return value.lower().strip()


class PostWaitlist(BaseModel):
    email: EmailStr
    answers: dict = {}
    # Honeypot + Turnstile (same rationale as PostRequestOtp).
    website: Optional[str] = Field(default=None, max_length=256)
    turnstile_token: Optional[str] = Field(default=None, max_length=4096)
    # See PostRequestOtp.inviter_code docstring.
    inviter_code: Optional[str] = Field(
        default=None,
        min_length=7,
        max_length=7,
        pattern=r"^[0-9A-HJKM-NP-TV-Z]+$",
    )

    @field_validator('email', mode='before')
    def validate_email(cls, value):
        return EmailStr._validate(value.lower().strip())

    @field_validator('answers', mode='before')
    def validate_answers(cls, value):
        """Constrain the jsonb blob so a malicious client can't shove
        arbitrary keys, multi-megabyte strings, or unknown fields into
        waitlist_signup.answers. Allowed keys mirror the wizard's
        ahavah-web/src/lib/waitlist.ts `WaitlistAnswers` type; everything
        else is silently dropped. Max body ~4KB so the row stays cheap to
        read (audit Data Integrity #5)."""
        if value is None or value == "":
            return {}
        if not isinstance(value, dict):
            raise ValueError('answers must be an object')

        # Tightest known shape — keep in sync with WaitlistAnswers in
        # ahavah-web/src/lib/waitlist.ts. Mismatch here silently drops
        # the user's demographic answers — the row stays empty and the
        # cron later spams them with the "complete your onboarding"
        # re-engagement email. Verified against actual prod payloads
        # 2026-06-04.
        ALLOWED = frozenset({
            'sex',
            'country',
            'region',
            'assembly',
            'intent',
            'relocate_willing',
            'family',
            'ethnicity',
            'nationality',
            'referral_source',
            'referral_other',
        })

        cleaned: dict = {}
        for k, v in value.items():
            if not isinstance(k, str) or k not in ALLOWED:
                continue
            # Per-value cap: small primitives and short lists only.
            if isinstance(v, str):
                if len(v) > 256:
                    raise ValueError(f'answers.{k} too long')
                cleaned[k] = v
            elif isinstance(v, bool) or isinstance(v, int):
                cleaned[k] = v
            elif isinstance(v, list):
                if len(v) > 16:
                    raise ValueError(f'answers.{k} too many entries')
                if any(not isinstance(x, str) or len(x) > 64 for x in v):
                    raise ValueError(f'answers.{k} contains invalid entries')
                cleaned[k] = v
            elif v is None:
                continue
            else:
                raise ValueError(f'answers.{k} has unsupported type')

        # Total payload cap as a defense in depth.
        import json as _json
        if len(_json.dumps(cleaned)) > 4096:
            raise ValueError('answers too large')
        return cleaned


class PostWaitlistCheck(BaseModel):
    """Public POST /waitlist/check body — read-only existence probe for the
    onboarding email step, so a returning registrant can be short-circuited."""
    email: EmailStr

    @field_validator('email', mode='before')
    def validate_email(cls, value):
        return EmailStr._validate(str(value).lower().strip())


class PostAccountCheck(BaseModel):
    """Public POST /account-check body — read-only existence probe for the
    sign-up email step. The web uses it to detect a returning user before
    sending a meaningless OTP through the sign-up flow."""
    email: EmailStr

    @field_validator('email', mode='before')
    def validate_email(cls, value):
        return EmailStr._validate(str(value).lower().strip())


class PostBetaTester(BaseModel):
    """Public POST /beta-tester body. The email is the waitlist/lead address the
    user just entered on the waitlist completion screen; there is no account yet
    (person_id is recorded as NULL)."""
    email: EmailStr
    # Honeypot + Turnstile (same rationale as PostRequestOtp).
    website: Optional[str] = Field(default=None, max_length=256)
    turnstile_token: Optional[str] = Field(default=None, max_length=4096)
    # See PostRequestOtp.inviter_code docstring.
    inviter_code: Optional[str] = Field(
        default=None,
        min_length=7,
        max_length=7,
        pattern=r"^[0-9A-HJKM-NP-TV-Z]+$",
    )

    @field_validator('email', mode='before')
    def validate_email(cls, value):
        return EmailStr._validate(str(value).lower().strip())


class PostReferralClick(BaseModel):
    """Public POST /referral-click body. Fire-and-forget click logger hit by
    ahavah-web's /i/<code> Route Handler so we can see whether referral links
    are being clicked even when the user never signs up."""
    # The code as requested in the URL, normalized to uppercase by the
    # route handler before posting. May not pass the Crockford regex —
    # we still record the click for visibility into bot/tamper traffic.
    code: str = Field(min_length=1, max_length=64)
    # Whether the code passed the route handler's Crockford check.
    # Lets us filter "real" clicks from regex-rejected hits in queries.
    well_formed: bool = False
    # Raw User-Agent — for classifying mobile/desktop/bot in queries.
    user_agent: Optional[str] = Field(default=None, max_length=512)


class PostGrantEntitlement(BaseModel):
    """Admin POST /admin/users/:uuid/entitlements body. `name` is one of the
    names the drawer offers: free text stored any typo as an entitlement
    (TEC-1845 admin audit). Revoke still takes any name, so a bogus one can
    be removed."""
    name: Literal['premium', 'founding_member', 'boost_pack']
    expires_at: Optional[datetime] = None
    reason: str = Field(min_length=1, max_length=512)


class PostTokenAdjust(BaseModel):
    """Admin POST /admin/users/:uuid/tokens body — credit if delta>0 else debit."""
    delta: int = Field(ge=-1000, le=1000)
    reason: str = Field(min_length=1, max_length=512)


class PatchRoles(BaseModel):
    """Admin PATCH /admin/users/:uuid/roles body. Only 'admin', 'mod' and 'tester' are accepted."""
    add: list[str] = Field(default_factory=list)
    remove: list[str] = Field(default_factory=list)
    reason: str = Field(min_length=1, max_length=512)


class PostLifecycle(BaseModel):
    """Admin POST /admin/users/:uuid/{deactivate,reactivate,clear-onboardee} body."""
    reason: str = Field(min_length=1, max_length=512)


class DeletePerson(BaseModel):
    """Admin DELETE /admin/users/:uuid body — `confirm_email` must match person.email."""
    confirm_email: str = Field(min_length=3, max_length=320)
    reason: str = Field(min_length=1, max_length=512)


class PostBan(BaseModel):
    """Admin POST /admin/users/:uuid/ban body (TEC-2441). `confirm_email` must
    match person.email; `thank_reporters` writes a thank-you notice to each
    member who reported them."""
    confirm_email: str = Field(min_length=3, max_length=320)
    reason: str = Field(min_length=1, max_length=512)
    thank_reporters: bool = True


class PostFeedback(BaseModel):
    """Public POST /feedback body. Stored + emailed to admin. Email is optional
    (anonymous-friendly); category is constrained; message is required."""
    category: str = Field(pattern=r'^(idea|problem|praise|other)$')
    message: str = Field(min_length=1, max_length=2000)
    email: Optional[EmailStr] = None
    path: Optional[str] = Field(default=None, max_length=512)
    user_agent: Optional[str] = Field(default=None, max_length=2048)
    # Honeypot: a hidden field real users never fill. Bots that fill it get
    # silently dropped by the route. Capped so it can't be used to bloat input.
    website: Optional[str] = Field(default=None, max_length=256)

    @field_validator('message', mode='before')
    def strip_message(cls, value):
        return str(value or '').strip()

    @field_validator('email', mode='before')
    def normalize_email(cls, value):
        # Empty string / whitespace -> None (field stays optional). A real
        # value is lowercased + EmailStr-validated like the other models.
        if value is None or not str(value).strip():
            return None
        return EmailStr._validate(str(value).lower().strip())


class PostFeedbackFixed(BaseModel):
    """Admin POST /admin/system/feedback/<id>/fixed body (report rewards plan,
    3 Nov 2026). `notice_line` is the one line the member reads; the service
    trims it and holds it to 200 characters. `reward` False writes the notice
    without paying."""
    notice_line: str = Field(min_length=1, max_length=2000)
    reward: bool


class PostWaitingNote(BaseModel):
    """Admin POST /admin/community/waiting/<uuid>/note body (TEC-2210). The
    service trims `note` and refuses it as bad_note when it is empty, over
    600 characters, or holds a link or an angle bracket, so a missing note
    answers the same 400 as an empty one."""
    note: Optional[str] = None


class PostCheckOtp(BaseModel):
    otp: str = Field(pattern=r"^\d{6}$")
    # Optional acquisition tag. Only stamped onto NEW onboardees (never
    # existing members): a couple tool's source, the marriage checklist's
    # old name, which is stored as tool:checklist, event:{slug} from a
    # gathering's join link (TEC-1845), or alert:visitor from the visitor
    # alert email's sign-up link (TEC-1929); service.leads.sources.signup_source.
    # Anything else, a value over 60 characters or not a string included,
    # reads as no source: a value the web did not expect must never be a
    # 400 that blocks sign-in.
    source: Optional[str] = Field(None, max_length=60)

    @field_validator('source', mode='before')
    @classmethod
    def _source_or_none(cls, v):
        return v if isinstance(v, str) and len(v) <= 60 else None


class PostFinishOnboarding(BaseModel):
    """POST /finish-onboarding body. `spotlight_ref` is the per-click
    RECEIPT the web app read back from its `ahavah.spotlight_ref` cookie
    (spec 3.4, as amended by Wave 3b) -- forwarded so
    `service.spotlight.attribution.attribute_signup` can credit the one
    click that led to this sign-up. The field name predates the change: it
    used to carry the shared /s/<key> campaign-link key, which every viewer
    of a caption can read and so could never prove a particular visitor
    clicked. The name and the wire shape are unchanged, but a bare
    campaign-link key is no longer accepted: the compatibility window that
    once allowed one is closed, and only a receipt earns credit now.
    Optional: omitted (or invalid/unknown/stale) is a silent no-op there,
    so every existing client that doesn't send it keeps working."""
    spotlight_ref: Optional[str] = Field(default=None, max_length=32)
    # Where the member came from (finding 42). Typed Any on purpose: the
    # values are visitor-controlled, and service.person.attribution drops
    # what it does not accept instead of failing onboarding over it.
    first_touch: Optional[Any] = None
    heard_about: Optional[Any] = None
    # A tester link's code (TEC-2355), kept by the web from ahavah.app/t/<code>.
    # A value that is not a string of 1 to 64 characters reads as none: a
    # code can never fail a sign-up.
    # repr=False keeps it out of a repr, such as Sentry's copy of frame locals.
    tester_code: Optional[str] = Field(default=None, repr=False)

    @field_validator('tester_code', mode='before')
    @classmethod
    def _tester_code_or_none(cls, v):
        return v if isinstance(v, str) and 0 < len(v) <= 64 else None


class PostTesterLinkClaim(BaseModel):
    """POST /tester-link/claim body (TEC-2355). repr=False keeps the code out
    of a repr, such as Sentry's copy of frame locals."""
    code: str = Field(min_length=1, max_length=64, repr=False)


class PostAdminTesterLink(BaseModel):
    """POST /admin/tester-links body (TEC-2355). The route trims `label` and
    answers 400 unless it is 1 to 80 characters."""
    label: Optional[Any] = None


class MarriageChecklistAnswer(BaseModel):
    """One answered checklist item. Sent to /marriage-checklist/send it is
    composed into the results email and discarded. In the checklist v2 it
    is the stored shape of a tool_answer, kept behind a private link
    (service/tools/checklist.py). Scripture items carry `ref` (e.g.
    "Ephesians 5:22-33"); the couple's own items carry `title`."""
    section: Literal['biblical', 'nice-to-have', 'challenge']
    ref: Optional[str] = Field(default=None, max_length=60)
    title: Optional[str] = Field(default=None, max_length=200)
    importance: int = Field(ge=1, le=5)
    # Absent for nice-to-haves (no stance question on the couple's own wishes).
    stance: Optional[Literal['agree', 'disagree', 'other']] = None
    frequency: Optional[Literal['daily', 'weekly', 'monthly', 'yearly']] = None
    # "What does this mean to you?" (scripture) / "Your notes" (own items).
    comment: Optional[str] = Field(default=None, max_length=1000)
    # The respondent's own practical examples.
    examples: List[str] = Field(default_factory=list, max_length=10)
    # Free text shown when stance is "other".
    other_note: Optional[str] = Field(default=None, max_length=500)

    @field_validator('examples')
    @classmethod
    def _cap_example_length(cls, v: List[str]) -> List[str]:
        return [e[:300] for e in v]


class PostMarriageChecklistSend(BaseModel):
    spouse_email: EmailStr
    role: Optional[Literal['husband', 'wife']] = None
    answers: List[MarriageChecklistAnswer] = Field(min_length=1, max_length=60)


class PostChangeEmailRequest(BaseModel):
    """POST /account/change-email-request body."""
    new_email: EmailStr

    @field_validator('new_email', mode='before')
    def validate_new_email(cls, value):
        return EmailStr._validate(value.lower().strip())


class PostChangeEmailVerify(BaseModel):
    """POST /account/change-email-verify body — OTP is 6 hex chars
    (uppercase) per the change_email_request implementation.
    Looser pattern than the digits-only signup OTP."""
    otp: str = Field(pattern=r"^[0-9A-Fa-f]{6}$")


class PostCheckoutWeb(BaseModel):
    """POST /checkout/web body — frontend sends the tier key
    ('month' | 'quart' | 'year') matching the paywall TIERS array."""
    tier_key: str = Field(pattern=r"^(month|quart|year)$")


class PostCheckoutTokens(BaseModel):
    """POST /checkout/tokens body — frontend sends the bundle SKU
    ('single' | 'starter' | 'plus' | 'pro') matching the token store UI."""
    sku: str = Field(pattern=r"^(single|starter|plus|pro)$")


class PushSubscriptionKeys(BaseModel):
    p256dh: str = Field(min_length=1, max_length=256)
    auth: str = Field(min_length=1, max_length=128)


class PostNotificationsSubscribe(BaseModel):
    """POST /notifications/subscribe body — exact shape returned by
    swReg.pushManager.subscribe().toJSON() in the browser."""
    endpoint: str = Field(min_length=1, max_length=2048)
    keys: PushSubscriptionKeys
    # The device's IANA time zone (TEC-1845), from the web's
    # Intl.DateTimeFormat. Unbounded here on purpose: anything the server
    # cannot read is stored as None by service.notifications.clean_tz, so
    # an odd value never stops a device from subscribing.
    tz: Optional[str] = None


class DeleteNotificationsSubscribe(BaseModel):
    """DELETE /notifications/subscribe body — endpoint suffices to
    identify the device's subscription row for removal."""
    endpoint: str = Field(min_length=1, max_length=2048)


class PatchOnboardeeInfo(BaseModel):
    name: Optional[str] = Field(
        default=None,
        min_length=MIN_NAME_LEN,
        max_length=MAX_NAME_LEN,
    )
    date_of_birth: Optional[str] = None
    location: Optional[str] = Field(default=None, min_length=1)
    gender: Optional[str] = Field(default=None, min_length=1)
    other_peoples_genders: Optional[List[str]] = Field(default=None, min_length=1)
    # Ahavah: Torah-observant fields (assembly, torahLevel, shabbat,
    # feastDays, polygyny, headCovering, tzitzit, calendar, interests,
    # personalityTraits, relocation, intent, etc.) round-trip as a
    # single JSONB blob. PatchOnboardeeInfo accepts the same shape so
    # the wizard can persist mid-onboarding; /finish-onboarding copies
    # onboardee.ahavah_extra into the new person.ahavah_extra.
    ahavah_extra: Optional[Dict[str, Any]] = None
    base64_file: Optional[Base64File] = None

    @field_validator('name', mode='before')
    @classmethod
    def strip_name(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return value
        return value.strip()

    @field_validator('other_peoples_genders')
    @classmethod
    def validate_other_peoples_genders(
        cls,
        value: Optional[List[str]],
    ) -> Optional[List[str]]:
        if value is None:
            return value
        for gender in value:
            if len(gender) < 1:
                raise ValueError('each gender must be at least 1 character long')
        return value

    @field_validator('date_of_birth')
    def age_must_be_18_or_up(cls, date_of_birth):
        if date_of_birth is None:
            return date_of_birth
        date_of_birth_date = datetime.strptime(date_of_birth, '%Y-%m-%d').date()
        today = date.today()
        age = relativedelta(today, date_of_birth_date).years
        if age < 18:
            raise ValueError('Age must be 18 or up')
        return date_of_birth

    @field_validator('name')
    def name_must_not_be_rude(cls, value):
        if value is None:
            return value
        if antiabuse.antirude.displayname.is_rude(value):
            raise ValueError('Too rude')
        return value

    @model_validator(mode='after')
    def check_exactly_one(self):
        if len(self.__pydantic_fields_set__) != 1:
            raise ValueError('Exactly one value must be set')

        [field_name] = self.__pydantic_fields_set__
        field_value = getattr(self, field_name)

        if field_value is None:
            raise ValueError(f'Field {field_name} must not be None')

        return self

    class Config:
        arbitrary_types_allowed = True


class DeleteOnboardeeInfo(BaseModel):
    files: List[int]

    @field_validator("files")
    @classmethod
    def validate_files(cls, files: List[int]) -> List[int]:
        for pos in files:
            if not (MIN_PHOTO_POSITION <= pos <= MAX_PHOTO_POSITION):
                raise ValueError("Invalid photo position")
        return files


class DeleteProfileInfo(BaseModel):
    files: Optional[List[int]] = Field(
        default=None,
        min_length=1,
        max_length=MAX_PHOTO_POSITION,
    )

    audio_files: Optional[List[int]] = Field(
        default=None,
        min_length=1,
        max_length=1,
    )

    @field_validator("files")
    @classmethod
    def validate_files(
        cls,
        files: Optional[List[int]],
    ) -> Optional[List[int]]:
        if files is None:
            return files
        for pos in files:
            if not (MIN_PHOTO_POSITION <= pos <= MAX_PHOTO_POSITION):
                raise ValueError("Invalid photo position")
        return files

    @field_validator("audio_files")
    @classmethod
    def validate_audio_files(
        cls,
        audio_files: Optional[List[int]],
    ) -> Optional[List[int]]:
        if audio_files is None:
            return audio_files
        for value in audio_files:
            if value != -1:
                raise ValueError("Audio file positions must be -1")
        return audio_files


class PatchProfileInfo(BaseModel):
    base64_file: Optional[Base64File] = None
    base64_audio_file: Optional[Base64AudioFile] = None
    photo_assignments: Optional[PhotoAssignments] = None
    # Ahavah change: post-onboarded users need to be able to change their
    # search preferences (e.g. switching `sex` on /profile/edit fans out
    # to {gender, other_peoples_genders}). Upstream only exposes this on
    # /onboardee-info — adding it here so it round-trips after onboarding.
    other_peoples_genders: Optional[List[str]] = Field(default=None, min_length=1)
    # Ahavah change: round-trip a JSON blob of Torah-observant profile
    # fields (assembly, torahLevel, shabbat, feastDays, polygyny, head
    # covering, tzitzit, interests, personalityTraits, etc.) that the
    # Duolicious schema doesn't model as columns. Validation lives on
    # the frontend's TypeScript enums in profile-schema.ts; the backend
    # just persists whatever shape the client sends, merged into the
    # existing ahavah_extra JSONB on the person row.
    ahavah_extra: Optional[Dict[str, Any]] = None
    # Community Spotlight consent (spec 3.1). Delegates to
    # service.spotlight.set_spotlight_opt_in via the dedicated branch in
    # patch_profile_info, which also stamps spotlight_opt_in_at on True.
    spotlight_opt_in: Optional[bool] = None
    name: Optional[str] = Field(
        default=None,
        min_length=MIN_NAME_LEN,
        max_length=MAX_NAME_LEN,
    )
    about: Optional[str] = Field(
        default=None,
        min_length=MIN_ABOUT_LEN,
        max_length=MAX_ABOUT_LEN,
    )
    gender: Optional[str] = None
    orientation: Optional[str] = None
    ethnicity: Optional[str] = None
    location: Optional[str] = None
    occupation: Optional[str] = Field(default=None, min_length=1, max_length=64)
    education: Optional[str] = Field(default=None, min_length=1, max_length=64)
    height: Optional[int] = None
    looking_for: Optional[str] = None
    smoking: Optional[str] = None
    drinking: Optional[str] = None
    drugs: Optional[str] = None
    long_distance: Optional[str] = None
    relationship_status: Optional[str] = None
    has_kids: Optional[str] = None
    wants_kids: Optional[str] = None
    exercise: Optional[str] = None
    religion: Optional[str] = None
    star_sign: Optional[str] = None
    units: Optional[str] = None
    chats: Optional[str] = None
    intros: Optional[str] = None
    verification_level: Optional[str] = None
    show_my_location: Optional[str] = None
    show_my_age: Optional[str] = None
    hide_me_from_strangers: Optional[str] = None
    browse_invisibly: Optional[str] = None
    public_profile: Optional[str] = None
    theme: Optional[Theme] = None
    # Phase W cutover (2026-05-15): direct ISO2 country PATCH so
    # /profile/edit changes move the user's /search pool. Validated
    # to 2-char shape in the SQL handler (length + ~ '^[A-Za-z]{2}$').
    country: Optional[str] = Field(default=None, min_length=2, max_length=2)
    # Phase W: languages_spoken (TEXT[]) — frontend sends BCP-47/ISO-639-1
    # codes (en, he) plus custom: prefixed entries. Stored verbatim so the
    # editor can round-trip the exact list. /search filters on
    # languages_spoken && preferred_languages.
    languages_spoken: Optional[List[str]] = Field(default=None, min_length=0)
    # Phase W: primary_language (TEXT) — single ISO code marking the user's
    # preferred language for translation. NULL when unset.
    primary_language: Optional[str] = Field(default=None, min_length=2, max_length=64)
    # Phase W cutover (2026-05-15) — "Require my matches to be verified".
    # Boolean stored as "Yes"/"No" string to match the rest of
    # PatchProfileInfo (show_my_age, hide_me_from_strangers, etc. follow
    # the same Yes/No convention). When set to "Yes" the discover query
    # excludes any candidate whose ahavah_verification_tier = 'none' AND
    # verification_level_id <= 1.
    verification_required: Optional[str] = None
    # Matchmaker (TEC-1845, 6.10): "Do not match me with members who share
    # conversations with a mentor". Off by default; an existing match is
    # untouched.
    no_mentor_shared_matches: Optional[bool] = None

    @model_validator(mode='after')
    def check_exactly_one(self):
        if len(self.__pydantic_fields_set__) != 1:
            raise ValueError('Exactly one value must be set')

        [field_name] = self.__pydantic_fields_set__
        field_value = getattr(self, field_name)

        if field_value is None:
            raise ValueError(f'Field {field_name} must not be None')

        return self

    @model_validator(mode='before')
    def strip_strs(cls, values):
        for key, val in values.items():
            values[key] = val.strip() if type(val) is str else val

        return values

    @field_validator('name')
    def name_must_not_be_rude(cls, value):
        if value is None:
            return value
        if antiabuse.antirude.displayname.is_rude(value):
            raise ValueError('Too rude')
        return value

    @field_validator('about')
    def about_must_not_be_rude(cls, value):
        if value is None:
            return value
        if antiabuse.antirude.profile.is_rude(value):
            raise ValueError('Too rude')
        return value

    @field_validator('about')
    def about_must_not_have_spam(cls, value):
        if value is None:
            return value
        if \
                has_url(value) or \
                detect_phone_numbers(value) or \
                has_solicitation(value):
            raise ValueError('Spam')
        return value

    @field_validator('occupation')
    def occupation_must_not_be_rude(cls, value):
        if value is None:
            return value
        if antiabuse.antirude.occupation.is_rude(value):
            raise ValueError('Too rude')
        return value

    @field_validator('education')
    def education_must_not_be_rude(cls, value):
        if value is None:
            return value
        if antiabuse.antirude.education.is_rude(value):
            raise ValueError('Too rude')
        return value

    class Config:
        arbitrary_types_allowed = True


class PostSearchFilter(BaseModel):
    class Age(BaseModel):
        min_age: Optional[int]
        max_age: Optional[int]

    class Height(BaseModel):
        min_height_cm: Optional[int]
        max_height_cm: Optional[int]

    gender: Optional[List[str]] = Field(default=None, min_length=1)
    orientation: Optional[List[str]] = Field(default=None, min_length=1)
    ethnicity: Optional[List[str]] = Field(default=None, min_length=1)
    age: Optional[Age] = None
    furthest_distance: Optional[int] = None
    height: Optional[Height] = None
    has_a_profile_picture: Optional[List[str]] = Field(default=None, min_length=1)
    looking_for: Optional[List[str]] = Field(default=None, min_length=1)
    smoking: Optional[List[str]] = Field(default=None, min_length=1)
    drinking: Optional[List[str]] = Field(default=None, min_length=1)
    drugs: Optional[List[str]] = Field(default=None, min_length=1)
    long_distance: Optional[List[str]] = Field(default=None, min_length=1)
    relationship_status: Optional[List[str]] = Field(default=None, min_length=1)
    has_kids: Optional[List[str]] = Field(default=None, min_length=1)
    wants_kids: Optional[List[str]] = Field(default=None, min_length=1)
    exercise: Optional[List[str]] = Field(default=None, min_length=1)
    religion: Optional[List[str]] = Field(default=None, min_length=1)
    star_sign: Optional[List[str]] = Field(default=None, min_length=1)

    people_you_messaged: Optional[str] = None
    people_you_skipped: Optional[str] = None

    @model_validator(mode='after')
    def check_exactly_one(self):
        if len(self.__pydantic_fields_set__) != 1:
            raise ValueError('Exactly one value must be set')

        [field_name] = self.__pydantic_fields_set__
        field_value = getattr(self, field_name)

        if field_name == 'furthest_distance':
            pass
        elif field_value is None:
            raise ValueError(f'Field {field_name} must not be None')

        return self

    class Config:
        arbitrary_types_allowed = True


class PostSearchFilterAnswer(BaseModel):
    question_id: int
    answer: Optional[bool]
    accept_unanswered: bool


class PostInboxInfo(BaseModel):
    person_uuids: List[str]


class PostJoinClub(BaseModel):
    name: str = Field(
        pattern=CLUB_PATTERN,
        min_length=1,
        max_length=CLUB_MAX_LEN,
    )

    @model_validator(mode='before')
    def validate_name(cls, values):
        name = values.get('name')

        if name is None:
            return values

        name = ' '.join(name.split())
        if len(name) < 1:
            raise ValueError('Name must be one or more characters long')

        values['name'] = name.lower().strip()

        return values


class PostLeaveClub(BaseModel):
    name: str = Field(
        pattern=CLUB_PATTERN,
        min_length=1,
        max_length=CLUB_MAX_LEN,
    )


class PostSkip(BaseModel):
    report_reason: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=10000,
    )

    @field_validator('report_reason', mode='before')
    @classmethod
    def strip_report_reason(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return value
        return value.strip()


class PostVerificationSelfie(BaseModel):
    base64_file: Base64File


class PatchNotificationPreferences(BaseModel):
    """Per-event push notification preferences. Mig 0013 adds the
    notification_preference table. Each field is optional so the
    client can PATCH a single toggle without resetting the others.
    Unlike PatchProfileInfo the "exactly one field" constraint does
    NOT apply — the /settings/notifications page may flip several
    toggles in one request when the user mass-disables push.
    """
    push_matches: Optional[bool] = None
    push_messages: Optional[bool] = None
    push_likes: Optional[bool] = None
    push_weekly_digest: Optional[bool] = None
    # Phase 2 (mig 0029): per-event x per-channel matrix. Email fallback
    # columns plus the two new events (verification, profile_views).
    email_messages: Optional[bool] = None
    email_matches: Optional[bool] = None
    email_likes: Optional[bool] = None
    push_verification: Optional[bool] = None
    email_verification: Optional[bool] = None
    push_profile_views: Optional[bool] = None
    email_profile_views: Optional[bool] = None
    # Quick questions (TEC-1845): push only, no email column.
    push_questions: Optional[bool] = None
    # Release 4 of the in-app plan (TEC-1845, migration 0086): push only,
    # each ignored while its push is dark.
    push_gathering_reminder: Optional[bool] = None
    push_new_guests: Optional[bool] = None
    push_match_played: Optional[bool] = None
    # Ahavah news and suggestions (TEC-2182, migration 0101): the push
    # composer and the weekly new-members push. Ignored while both are dark.
    push_announcements: Optional[bool] = None


class PutAnswer(BaseModel):
    """PUT /answers/<key> (TEC-1845). `keep_existing` is the email answer
    page's: it saves only when the member has no answer yet."""
    choice_key: str = Field(min_length=1, max_length=40)
    keep_existing: bool = False


class PostToolSession(BaseModel):
    """POST /tools/sessions (TEC-1845). `first_touch` is the device's
    first touch, typed Any as for /finish-onboarding: the server keeps only
    what service.person.attribution.clean_first_touch accepts."""
    kind: Literal['game', 'checklist']
    mode: Literal['me', 'us', 'knows_me', 'couple', 'single']
    first_touch: Optional[Any] = None


class ToolAnswerIn(BaseModel):
    question_key: str = Field(min_length=1, max_length=64)
    # Checked against the question by service.tools; null removes it.
    answer: Optional[Any] = None


class PostToolAnswers(BaseModel):
    role: Optional[Literal['husband', 'wife']] = None
    answers: List[ToolAnswerIn] = Field(default_factory=list, max_length=60)


class PostToolChatSession(BaseModel):
    """POST /tools/chat-sessions (TEC-1845, in-app plan release 4): the
    marriage checklist ('checklist') or the Us game ('game') with a match,
    from the chat with them. `with_uuid` is the match's person uuid;
    `display` the member's name on it, their profile's first name when
    left out."""
    kind: Literal['checklist', 'game']
    with_uuid: str = Field(min_length=1, max_length=64)
    display: Optional[str] = Field(default=None, min_length=1, max_length=80)


class PostToolClaim(BaseModel):
    display: str = Field(min_length=1, max_length=80)


class PostToolJoin(BaseModel):
    display: str = Field(min_length=1, max_length=80)


class PostToolInviteEmail(BaseModel):
    """POST /tools/sessions/<id>/invite-email (TEC-1845). `email` is
    checked by service.leads.clean_email, as every lead address is, rather
    than EmailStr, which refuses reserved test domains."""
    email: str = Field(min_length=3, max_length=254)
    website: Optional[str] = None
    signup_stamp: Optional[str] = None


class PostPushTap(BaseModel):
    """POST /push-taps (TEC-1845): the web app landed on a ?src= URL. The
    question pushes' qpush, mpush and lpush, and the matchmaker's alert,
    introduction and both-said-yes pushes (plan 2026-10-22, fix 11). The
    push composer's apush, which carries the send's id in `send`, and the
    automatic pushes' lwpush, nnpush and uspush (TEC-2182). The owner's note
    push lands on wnpush (TEC-2277)."""
    src: Literal['qpush', 'mpush', 'lpush', 'mmalert', 'mmintro', 'mmtold',
                 'apush', 'lwpush', 'nnpush', 'uspush', 'wnpush']
    send: Optional[str] = None


class PatchAdminQuestion(BaseModel):
    """PATCH /admin/questions/<key> (TEC-1845): switch on or off, and/or
    new wording for some options, keyed by option key."""
    active: Optional[bool] = None
    labels: Optional[Dict[str, str]] = None


class PutQuestionDrop(BaseModel):
    prompt_key: str = Field(min_length=1, max_length=64)


class PostApproveDrops(BaseModel):
    live_on: List[str] = Field(min_length=1, max_length=12)


class PostVerificationMultiSelfie(BaseModel):
    """Silver verification: 3 selfies captured at different head poses
    in a single client-driven burst. Cron stores all three and runs the
    Bronze classifier with the sibling UUIDs included as claimed photos
    so the classifier confirms identity across the burst."""
    frames: List[Base64File] = Field(min_length=3, max_length=3)


class ValidDatetime(BaseModel):
    datetime: datetime

    @field_validator('datetime', mode='before')
    def _validate_iso8601(cls, v):
        """
        Allow None or anything `datetime.fromisoformat` can parse.
        Accept the common trailing ‘Z’ (UTC) designator as well.
        """
        if isinstance(v, datetime):
            return v
        try:
            return datetime.fromisoformat(v.replace('Z', '+00:00'))
        except ValueError:
            raise ValueError('`datetime` must be an ISO-8601 datetime')

class RevenuecatBase(BaseModel):
    model_config = ConfigDict(extra='ignore')

class InitialPurchaseEvent(RevenuecatBase):
    type: Literal['INITIAL_PURCHASE']
    app_user_id: str

class RenewalEvent(RevenuecatBase):
    type: Literal['RENEWAL']
    app_user_id: str

class ExpirationEvent(RevenuecatBase):
    type: Literal['EXPIRATION']
    app_user_id: str

class TransferEvent(RevenuecatBase):
    type: Literal['TRANSFER']
    transferred_to: List[str]
    transferred_from: List[str]

RevenuecatEvent = Annotated[
    Union[InitialPurchaseEvent, RenewalEvent, ExpirationEvent, TransferEvent],
    Field(discriminator='type'),
]

class PostRevenuecat(BaseModel):
    model_config = ConfigDict(extra='ignore')

    api_version: Optional[str] = None
    event: Optional[RevenuecatEvent] = None
    # keep the raw payload for unknown types (or failed parses)
    raw_event: Optional[Dict[str, Any]] = None
    raw_event_error: Optional[str] = None

    # one adapter reused for all validations
    _EVENT_ADAPTER: ClassVar[TypeAdapter] = TypeAdapter(RevenuecatEvent)

    @model_validator(mode='before')
    @classmethod
    def _coerce_event(cls, values: Dict[str, Any]) -> Dict[str, Any]:
        ev = values.get('event')
        if isinstance(ev, dict):
            try:
                # Try to parse into one of the known discriminated variants
                values['event'] = cls._EVENT_ADAPTER.validate_python(ev)
            except ValidationError as e:
                # Unknown type or bad payload → stash and null out event
                values['raw_event'] = ev
                values['raw_event_error'] = str(e)
                values['event'] = None
        return values


class PostMarkVisitorsChecked(BaseModel):
    time: Optional[datetime] = None


class PostDecision(BaseModel):
    """
    Phase W: record a like/pass against a prospect's profile.

    Frontend POSTs { profile_uuid, decision } to /decisions. On
    `like`, /decisions inserts into `liked` and creates an `ahavah_match`
    row when the reverse `liked` exists. On `nope`, it delegates to the
    existing /skip/by-uuid path (rate-limit + report semantics reused).
    """
    profile_uuid: str = Field(min_length=1, max_length=64)
    decision: Literal['like', 'nope']


class PostTakeBackLike(BaseModel):
    """'You liked' tab (2026-07-19): withdraw an outgoing like so the
    person returns to the caller's discover deck. Mirrors PostDecision's
    uuid shape; POSTed to /likes/outgoing/take-back."""
    profile_uuid: str = Field(min_length=1, max_length=64)


# ---------------------------------------------------------------------------
# Gatherings (TEC-1845). Addresses are checked by service.leads.clean_email,
# as every lead address is, rather than EmailStr, which refuses reserved
# test domains. Text is cleaned again in service.events.fields.
# ---------------------------------------------------------------------------

class PostHostRequest(BaseModel):
    """POST /host-requests: the request to host, with the address of the
    session a sign-in code left. From the app (TEC-1845, release 3) a
    member sends their own session and, for another address, the session
    the code step left for it as `address_token`."""
    name: str = Field(min_length=1, max_length=80)
    kind: Literal['assembly', 'fellowship_leader', 'ministry', 'other']
    city: Optional[str] = Field(default=None, max_length=80)
    country: Optional[str] = Field(default=None, max_length=80)
    about: Optional[str] = Field(default=None, max_length=1000)
    address_token: Optional[str] = Field(default=None, min_length=16, max_length=256)


class PostOrganiserLink(BaseModel):
    """POST /organisers/link: "Send me a new link" (export 4.9)."""
    email: str = Field(min_length=3, max_length=254)
    website: Optional[str] = Field(default=None, max_length=256)
    signup_stamp: Optional[str] = Field(default=None, max_length=256)


class PostYourAhavahCode(BaseModel):
    """POST /your-ahavah/code (TEC-1845, release 4): a sign-in code for the
    light sign-in. `website` is the hidden field and `signup_stamp` the
    page stamp, as on /organisers/link."""
    email: str = Field(min_length=3, max_length=254)
    website: Optional[str] = Field(default=None, max_length=256)
    signup_stamp: Optional[str] = Field(default=None, max_length=256)


class PostYourAhavahSession(BaseModel):
    """POST /your-ahavah/session: the handle /your-ahavah/code answered and
    the code the address received."""
    request_token: str = Field(min_length=1, max_length=128)
    code: str = Field(min_length=1, max_length=16)


class PostYourAhavahStartProfile(BaseModel):
    """POST /your-ahavah/start-profile (design 4.2): what the code step
    carries, so the sign-up is credited as it would be there. `source` as
    on /check-otp (anything unexpected reads as none) and `inviter_code` as
    on /request-otp."""
    source: Optional[str] = Field(None, max_length=60)
    inviter_code: Optional[str] = Field(
        default=None,
        min_length=7,
        max_length=7,
        pattern=r"^[0-9A-HJKM-NP-TV-Z]+$",
    )

    @field_validator('source', mode='before')
    @classmethod
    def _source_or_none(cls, v):
        return v if isinstance(v, str) and len(v) <= 60 else None


class EventDraftBody(BaseModel):
    """POST /organiser/events and PATCH /organiser/events/<slug>. Every
    field optional here: service.events.fields.clean_draft holds the rules,
    in full for a new draft and for the keys given in an edit."""
    title: Optional[str] = Field(default=None, max_length=400)
    starts_at: Optional[str] = Field(default=None, max_length=64)
    ends_at: Optional[str] = Field(default=None, max_length=64)
    tz: Optional[str] = Field(default=None, max_length=64)
    tz_label: Optional[str] = Field(default=None, max_length=64)
    mode: Optional[str] = Field(default=None, max_length=16)
    city: Optional[str] = Field(default=None, max_length=200)
    country: Optional[str] = Field(default=None, max_length=200)
    venue: Optional[str] = Field(default=None, max_length=600)
    venue_visibility: Optional[str] = Field(default=None, max_length=16)
    online_url: Optional[str] = Field(default=None, max_length=1000)
    description: Optional[str] = Field(default=None, max_length=6000)
    capacity: Optional[int] = None
    tags: Optional[List[str]] = Field(default=None, max_length=10)
    feast: Optional[str] = Field(default=None, max_length=32)
    show_going: Optional[bool] = None


class PostEventCancel(BaseModel):
    note: Optional[str] = Field(default=None, max_length=2000)


class PostAttended(BaseModel):
    attended: bool


class PostEventCover(BaseModel):
    """POST /organiser/events/<slug>/cover: the image as base64. The 10 MB
    limit is on the decoded bytes (service.events.manage.COVER_MAX_BYTES)."""
    image: str = Field(min_length=1, max_length=14_000_000)
    content_type: str = Field(min_length=1, max_length=32)


class PostEventRsvp(BaseModel):
    """POST /events/<slug>/rsvp. Name, party size and address are checked
    in service.events.rsvp, which answers bad_name, bad_party, bad_email."""
    name: str = Field(max_length=400)
    email: Optional[str] = Field(default=None, max_length=254)
    party_size: int
    share_email: bool = False
    news: bool = False
    website: Optional[str] = Field(default=None, max_length=256)
    signup_stamp: Optional[str] = Field(default=None, max_length=256)
    # The share tag of the page (host, guest, app, feed); anything else is
    # ignored (service.events.public.share_tag).
    share: Optional[str] = Field(default=None, max_length=16)


class PostInviteAhavah(BaseModel):
    """POST /invite-ahavah: a leader asks Ahavah to come. Text is cleaned in
    service.events.invites."""
    gathering: str = Field(max_length=600)
    dates: str = Field(max_length=400)
    place: str = Field(max_length=600)
    numbers: Optional[int] = None
    contact_name: str = Field(max_length=200)
    contact_email: str = Field(max_length=254)
    website: Optional[str] = Field(default=None, max_length=256)
    signup_stamp: Optional[str] = Field(default=None, max_length=256)


class PostAdminOrganiser(BaseModel):
    """POST /admin/events/organisers: Ahavah's own organiser, by default."""
    name: str = Field(min_length=1, max_length=80)
    email: str = Field(min_length=3, max_length=254)
    kind: Literal['assembly', 'fellowship_leader', 'ministry', 'other', 'ahavah'] = 'ahavah'


class PostAdminApproveOrganiser(BaseModel):
    kind: Optional[Literal['assembly', 'fellowship_leader', 'ministry', 'other', 'ahavah']] = None


class PostAdminDeclineOrganiser(BaseModel):
    """Refusing a request to host (TEC-1845, 8.7): the reason the organiser
    is emailed. Optional here, so an admin page from before it still
    declines; Admin > Events asks for it."""
    reason: Optional[str] = Field(default=None, max_length=500)


class PatchInviteRequest(BaseModel):
    status: Optional[Literal['new', 'contacted', 'planned', 'declined']] = None
    notes: Optional[str] = Field(default=None, max_length=2000)


class PostAhavahAttending(BaseModel):
    on: bool


# Matchmaker (TEC-1845). Values are checked in service/matchmaker, which
# answers {error, field} with the criterion that is wrong.

class PutDiscoverFilters(BaseModel):
    """PUT /discover-filters: the Filters sheet's choices (TEC-1845).
    service/discover_filters checks the keys and values."""
    filters: dict


class PutMemberAlert(BaseModel):
    """PUT /matchmaker/alert."""
    criteria: dict
    notify_push: bool = True
    notify_email: bool = True


class PostVisitorAlert(BaseModel):
    """POST /alerts: a visitor asks to be told when someone who fits joins."""
    email: str = Field(max_length=254)
    looking_for: Literal['man', 'woman']
    age_min: int
    age_max: int
    region: Optional[str] = Field(default=None, max_length=40)
    first_name: Optional[str] = Field(default=None, max_length=200)
    website: Optional[str] = Field(default=None, max_length=256)
    signup_stamp: Optional[str] = Field(default=None, max_length=256)


class PostAlertToken(BaseModel):
    """POST /alerts/confirm and /alerts/stop: the token from the link."""
    token: str = Field(min_length=1, max_length=200)


class PostRecommendation(BaseModel):
    """POST /recommendations: introduce a single to Ahavah (5a). A visitor
    must give their first name."""
    email: str = Field(max_length=254)
    note: Optional[str] = Field(default=None, max_length=2000)
    first_name: Optional[str] = Field(default=None, max_length=200)
    website: Optional[str] = Field(default=None, max_length=256)
    signup_stamp: Optional[str] = Field(default=None, max_length=256)


class PostIntroduction(BaseModel):
    """POST /introductions: suggest two members to each other (5b). The
    note is checked in service.matchmaker (1 to 500 characters)."""
    a_uuid: str = Field(max_length=64)
    b_uuid: str = Field(max_length=64)
    note: str = Field(max_length=2000)


class PostMentorInvite(BaseModel):
    """POST /mentor/invite: a single invites their mentor (6.1)."""
    email: str = Field(max_length=254)
    relation: str = Field(max_length=20)
    website: Optional[str] = Field(default=None, max_length=256)
    signup_stamp: Optional[str] = Field(default=None, max_length=256)


class PostMentorSession(BaseModel):
    """POST /mentor/session: from an invitation link, or (no token) from
    the sign-in code's session."""
    invite_token: Optional[str] = Field(default=None, max_length=200)


class PutMentorNote(BaseModel):
    """PUT /mentor/singles/<uuid>/notes/<uuid>: empty deletes the note."""
    note: Optional[str] = Field(default=None, max_length=4000)
