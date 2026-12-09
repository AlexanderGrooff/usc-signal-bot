"""USC API client for gym reservations."""

import json
import logging
from datetime import datetime
from functools import wraps
from typing import Any, Callable, Dict, List, Optional, TypeGuard, TypeVar
from zoneinfo import ZoneInfo

import httpx
from dateparser import parse
from pydantic import BaseModel, ValidationError, field_serializer
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from usc_signal_bot.config import USCCreds

T = TypeVar("T")

# All chat-input dates are in Amsterdam timezone.
# All dates in the USC API are in UTC.
AMSTERDAM_TZ = ZoneInfo("Europe/Amsterdam")
UTC_TZ = ZoneInfo("UTC")


def _format_validation_location(location: tuple[Any, ...]) -> str:
    """Format a Pydantic error location for logs and user-visible errors."""
    return ".".join(str(part) for part in location) if location else "<root>"


def _format_slot_validation_error(error: ValidationError, slot: Any, index: int) -> str:
    """Build a concise error message for a single invalid slot payload."""
    error_details = error.errors(include_url=False)
    detail_parts: list[str] = []

    for err in error_details:
        field = _format_validation_location(err.get("loc", ()))
        value = repr(err.get("input"))
        detail_parts.append(f"{field}: {err.get('msg')} (value={value})")

    slot_preview = (
        {
            "startDate": slot.get("startDate"),
            "endDate": slot.get("endDate"),
            "bookableProductId": slot.get("bookableProductId"),
            "linkedProductId": slot.get("linkedProductId"),
            "isAvailable": slot.get("isAvailable"),
        }
        if isinstance(slot, dict)
        else slot
    )

    return (
        f"slot_index={index}: errors=[{'; '.join(detail_parts)}]; " f"slot_preview={slot_preview}"
    )


def _is_retryable_error(exception: Exception) -> bool:
    """Check if an exception is retryable.

    Args:
        exception: The exception to check

    Returns:
        bool: True if the exception is retryable, False otherwise
    """
    # Retry on network errors and timeouts
    if isinstance(exception, (httpx.NetworkError, httpx.TimeoutException)):
        return True

    # Retry on any HTTP status code >= 400
    if isinstance(exception, httpx.HTTPStatusError):
        status_code = exception.response.status_code
        return status_code >= 400

    # Retry on Pydantic ValidationError (invalid API response data)
    if isinstance(exception, ValidationError):
        return True

    # Check if RuntimeError wraps an HTTPStatusError or ValidationError (from our error handling)
    if isinstance(exception, RuntimeError) and exception.__cause__ is not None:
        if isinstance(exception.__cause__, httpx.HTTPStatusError):
            status_code = exception.__cause__.response.status_code
            return status_code >= 400
        if isinstance(exception.__cause__, ValidationError):
            return True

    return False


def retry_api_call(func: Callable[..., T]) -> Callable[..., T]:
    """Decorator to retry API calls with exponential backoff.

    Retries on network errors, timeouts, and HTTP status codes >= 400.
    Uses exponential backoff: 1s, 2s, 4s, 8s.
    Maximum 4 retry attempts.

    Args:
        func: The async function to wrap

    Returns:
        Wrapped function with retry logic
    """

    def _log_retry(retry_state: Any) -> None:
        """Log retry attempt."""
        exception = retry_state.outcome.exception() if retry_state.outcome.failed else None
        if exception:
            logging.warning(
                f"Retrying {func.__name__} (attempt {retry_state.attempt_number}) "
                f"after {type(exception).__name__}: {exception}"
            )
        else:
            logging.warning(f"Retrying {func.__name__} (attempt {retry_state.attempt_number})")

    retry_decorator = retry(
        stop=stop_after_attempt(4),
        wait=wait_exponential(multiplier=1, min=1, max=8),
        retry=retry_if_exception(_is_retryable_error),
        reraise=True,
        before_sleep=_log_retry,
    )

    @wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> T:
        return await retry_decorator(func)(*args, **kwargs)

    return wrapper


class Auth(BaseModel):
    """USC authentication response."""

    scope: str
    id_token: str
    expires_in: str
    token_type: str
    access_token: str
    refresh_token: str


class Member(BaseModel):
    """USC member information."""

    id: int
    email: str


class BookableSlot(BaseModel):
    """USC bookable slot information."""

    startDate: datetime
    endDate: datetime
    isAvailable: bool
    linkedProductId: int  # Timeslot
    bookableProductId: int  # Squash court number


class BookableSlotsResponse(BaseModel):
    """USC bookable slots response."""

    data: List[BookableSlot]
    page: int
    count: int
    total: int
    pageCount: int


class BookingParams(BaseModel):
    """USC booking parameters."""

    bookableLinkedProductId: int
    bookableProductId: int
    clickedOnBook: bool
    startDate: datetime
    endDate: datetime
    invitedGuests: List[str]
    invitedMemberEmails: List[str]
    invitedOthers: List[str]
    secondaryPurchaseMessage: Optional[str] = None
    primaryPurchaseMessage: Optional[str] = None

    @field_serializer("startDate", "endDate")
    def format_timestamp(self, value: datetime) -> str:
        return value.astimezone(UTC_TZ).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class BookingData(BaseModel):
    """USC booking data."""

    organizationId: Optional[str] = None
    memberId: int
    primaryPurchaseMessage: Optional[str] = None
    secondaryPurchaseMessage: Optional[str] = None
    params: BookingParams
    dateOfRegistration: Optional[str] = None


class USCClient:
    """USC API client."""

    BASE_URL = "https://backbone-web-api.production.uva.delcom.nl"
    FROM_TIME = "10:00:00.000"
    UNTIL_TIME = "19:00:00.000"

    def __init__(self, config: Optional[USCCreds] = None) -> None:
        """Initialize the USC client."""
        timeout = httpx.Timeout(10.0, connect=10.0, read=30.0)
        limits = httpx.Limits(max_keepalive_connections=5, max_connections=10)
        self.client = httpx.AsyncClient(base_url=self.BASE_URL, timeout=timeout, limits=limits)
        self.auth: Optional[Auth] = None
        self.config = config or USCCreds(bookingMembers=[])

    def _auth_headers(self, include_content_type: bool = True) -> Dict[str, str]:
        """Build the standard authenticated request headers for USC."""
        if not self.auth:
            raise RuntimeError("Not authenticated")

        headers = {
            "Authorization": f"{self.auth.token_type} {self.auth.access_token}",
            "x-platform": "CF",
            "x-custom-lang": "en",
        }
        if include_content_type:
            headers["Content-Type"] = "application/json"
        if self.config.userRoleId is not None:
            headers["x-user-role-id"] = str(self.config.userRoleId)
        return headers

    @retry_api_call
    async def authenticate(self, username: str, password: str) -> Auth:
        """Authenticate with USC.

        Args:
            username: USC username/email
            password: USC password

        Returns:
            Auth: Authentication response
        """
        response = await self.client.post(
            "/auth",
            json={"email": username, "password": password},
            headers={"Content-Type": "application/json"},
        )
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            logging.error(f"Error authenticating with USC: {e}")
            logging.error(f"Response: {response.text}")
            raise RuntimeError(
                f"Error authenticating with USC: {e}; response: {response.text}"
            ) from e
        self.auth = Auth(**response.json())
        logging.info(f"Authenticated with USC: {self.auth}")
        return self.auth

    @retry_api_call
    async def get_slots(self, date: str | datetime) -> BookableSlotsResponse:
        """Get available slots for a date.

        Args:
            date: Date to get slots for (in Amsterdam timezone)

        Returns:
            BookableSlotsResponse: Available slots
        """
        date = _parse_ams_date(date)

        if not self.config.activityProductIds:
            raise RuntimeError("No USC activity product ids configured")

        start_of_day = date.replace(hour=0, minute=0, second=0, microsecond=0)
        end_of_day = date.replace(hour=23, minute=59, second=59, microsecond=999000)

        logging.info(
            "Getting slots from %s to %s for activity product ids %s",
            start_of_day.astimezone(UTC_TZ).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            end_of_day.astimezone(UTC_TZ).strftime("%Y-%m-%dT%H:%M:%S.999Z"),
            self.config.activityProductIds,
        )
        params = {
            "s": json.dumps(
                {
                    "activityProductIds": {"$in": self.config.activityProductIds},
                    "startDate": {
                        "$gte": start_of_day.astimezone(UTC_TZ).strftime("%Y-%m-%dT%H:%M:%S.000Z")
                    },
                    "endDate": {
                        "$lte": end_of_day.astimezone(UTC_TZ).strftime("%Y-%m-%dT%H:%M:%S.999Z")
                    },
                }
            ),
        }

        response = await self.client.get(
            "/products/bookable-slots",
            params=params,
            headers=self._auth_headers(),
        )
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            logging.error(f"Error getting slots: {e}")
            logging.error(f"Response: {response.text}")
            raise RuntimeError(f"Error getting slots: {e}; response: {response.text}") from e
        data = response.json()

        raw_slots = data.get("data", [])
        slots: list[BookableSlot] = []
        invalid_slot_errors: list[str] = []
        first_validation_error: ValidationError | None = None

        for index, slot in enumerate(raw_slots):
            try:
                slots.append(BookableSlot(**slot))
            except ValidationError as e:
                if first_validation_error is None:
                    first_validation_error = e
                invalid_slot_errors.append(_format_slot_validation_error(e, slot, index))

        if invalid_slot_errors:
            summary = (
                f"Skipped {len(invalid_slot_errors)} invalid slot(s) from USC response; "
                f"returning {len(slots)} valid slot(s). Examples: "
                + " | ".join(invalid_slot_errors[:3])
            )
            logging.warning(summary)
            logging.debug("Full slot validation issues: %s", invalid_slot_errors)
            logging.debug("Full invalid slot response: %s", data)

        if not slots and invalid_slot_errors:
            response_summary = (
                "Invalid slot data received from API: "
                f"all {len(invalid_slot_errors)} slot(s) were invalid; "
                f"response_summary=count={data.get('count')}, total={data.get('total')}, "
                f"page={data.get('page')}, pageCount={data.get('pageCount')}, "
                f"slot_count={len(raw_slots)}; "
                f"examples={' | '.join(invalid_slot_errors[:3])}"
            )
            raise RuntimeError(response_summary) from first_validation_error

        return BookableSlotsResponse(data=slots, **{k: v for k, v in data.items() if k != "data"})

    async def get_slots_for_booking(
        self, date: datetime | str, num_slots: int
    ) -> List[BookableSlot]:
        """Get the required number of slots for a booking at the specified date.

        Args:
            date: The date and time to get slots for
            num_slots: The number of slots needed

        Returns:
            List of available slots matching the requirements

        Raises:
            RuntimeError if not enough slots are available
        """
        date = _parse_ams_date(date)

        # Get all available slots for the time
        slots_response = await self.get_slots(date)
        grouped_slots = self.format_slots(slots_response.data)

        # Get slots for the specific time
        time_key = _to_dict_key(date)
        if time_key not in grouped_slots:
            raise RuntimeError(f"No slots available for {date}")

        available_slots = grouped_slots[time_key]
        if len(available_slots) < num_slots:
            raise RuntimeError(
                f"Not enough slots available. Need {num_slots} slots but only found {len(available_slots)}"
            )

        # Return exactly the number of slots needed
        return available_slots[:num_slots]

    @retry_api_call
    async def get_member(self) -> Member:
        """Get the current member's information.

        Returns:
            Member: Member information
        """
        response = await self.client.get(
            "/auth",
            params={"cf": 0},
            headers=self._auth_headers(),
        )
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            logging.error(f"Error getting member: {e}")
            logging.error(f"Response: {response.text}")
            raise RuntimeError(f"Error getting member: {e}; response: {response.text}") from e
        return Member(**response.json())

    def create_booking_data(
        self, member_id: int, members: List[str], slot: BookableSlot
    ) -> BookingData:
        """Create booking data for a slot.

        Args:
            member_id: Member ID making the booking
            members: List of member emails to invite
            slot: Slot to book

        Returns:
            BookingData: Booking data
        """
        # 2 members and the member making the booking
        assert len(members) <= 2, "Only 2 members can be invited to a slot"

        return BookingData(
            memberId=member_id,
            params=BookingParams(
                bookableLinkedProductId=slot.linkedProductId,
                bookableProductId=slot.bookableProductId,
                clickedOnBook=True,
                startDate=slot.startDate,
                endDate=slot.endDate,
                invitedGuests=[],
                invitedMemberEmails=members,
                invitedOthers=[],
            ),
        )

    @retry_api_call
    async def book_slot(self, booking_data: BookingData) -> Dict[str, Any]:
        """Book a slot.

        Args:
            booking_data: Booking data

        Returns:
            Dict[str, Any]: Booking response
        """
        response = await self.client.post(
            "/participations",
            data=booking_data.model_dump_json(),  # type: ignore
            headers=self._auth_headers(),
        )
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            logging.error(f"Error booking slot: {e}")
            logging.error(f"Response: {response.text}")
            message = response.text
            try:
                payload = response.json()
                if isinstance(payload, dict):
                    message = payload.get("message") or payload.get("error") or response.text
            except Exception:
                pass
            raise RuntimeError(
                f"Error booking slot: {message}; booking data: {booking_data.model_dump_json()}"
            ) from e
        return response.json()

    @retry_api_call
    async def get_product_names(self, product_ids: List[int]) -> Dict[int, str]:
        """Get display names for a list of bookable product IDs.

        Args:
            product_ids: Bookable product IDs to resolve

        Returns:
            Dict[int, str]: Mapping from product ID to display name
        """
        unique_ids = sorted({pid for pid in product_ids if _is_valid_int(pid)})
        if not unique_ids:
            return {}

        params = {
            "s": json.dumps({"id": {"$in": unique_ids}}),
            "fields": "id,description",
            "join": "translations",
        }
        response = await self.client.get(
            "/products",
            params=params,
            headers=self._auth_headers(),
        )
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            logging.error(f"Error getting product names: {e}")
            logging.error(f"Response: {response.text}")
            raise RuntimeError(
                f"Error getting product names: {e}; response: {response.text}"
            ) from e

        payload = response.json()
        raw_products = payload.get("data", []) if isinstance(payload, dict) else payload
        if not isinstance(raw_products, list):
            return {}

        names: Dict[int, str] = {}
        for item in raw_products:
            if not isinstance(item, dict):
                continue
            product_id = item.get("id")
            if not _is_valid_int(product_id):
                continue
            name = extract_product_name(item)
            if name:
                names[product_id] = name
        return names

    async def close(self) -> None:
        """Close the client."""
        await self.client.aclose()

    async def get_matching_slot(self, date: datetime) -> Optional[BookableSlot]:
        """Get the first matching slot for a date.

        Args:
            date: Date to get matching slot for (in Amsterdam timezone)

        Returns:
            Optional[BookableSlot]: Matching slot
        """
        # Ensure date has timezone info
        if date.tzinfo is None:
            date = date.replace(tzinfo=AMSTERDAM_TZ)
        elif date.tzinfo != AMSTERDAM_TZ:
            date = date.astimezone(AMSTERDAM_TZ)

        slots = await self.get_slots(date)
        grouped_slots = self.format_slots(slots.data)
        try:
            return grouped_slots[_to_dict_key(date)][0]
        except (KeyError, IndexError) as e:
            raise RuntimeError(f"No available slot found for {date}") from e

    def format_slots(self, slots: List[BookableSlot]) -> Dict[str, List[BookableSlot]]:
        """Group slots by start time, filter out unavailable slots, and format the dates.

        Args:
            slots: List of slots

        Returns:
            Dict[str, List[BookableSlot]]: Grouped slots, sorted by start date
        """
        grouped = {}
        from_time = datetime.strptime(self.FROM_TIME, "%H:%M:%S.%f").time()
        until_time = datetime.strptime(self.UNTIL_TIME, "%H:%M:%S.%f").time()
        for slot in slots:
            if not slot.isAvailable:
                continue
            copiedSlot = slot.model_copy()
            copiedSlot.startDate = offset_slot_date(copiedSlot.startDate)
            copiedSlot.endDate = offset_slot_date(copiedSlot.endDate)

            # Filter out slots that are not in the range of start/end times
            slot_time = copiedSlot.startDate.time()
            if slot_time < from_time or slot_time > until_time:
                continue

            if _to_dict_key(copiedSlot.startDate) not in grouped:
                grouped[_to_dict_key(copiedSlot.startDate)] = []
            grouped[_to_dict_key(copiedSlot.startDate)].append(copiedSlot)
        return dict(sorted(grouped.items()))


def _is_valid_int(value: Any) -> TypeGuard[int]:
    """Return True if value is an int and not a bool."""
    return isinstance(value, int) and not isinstance(value, bool)


def extract_product_name(product: Dict[str, Any]) -> Optional[str]:
    """Extract the preferred display name from a USC product dict.

    Prefers the English translation description, then the top-level product
    description, then the first non-empty translation description.
    """
    translations = product.get("translations")
    if isinstance(translations, list):
        for translation in translations:
            if not isinstance(translation, dict):
                continue
            if translation.get("language") == "en":
                desc = translation.get("description")
                if isinstance(desc, str) and desc.strip():
                    return desc.strip()

    top_desc = product.get("description")
    if isinstance(top_desc, str) and top_desc.strip():
        return top_desc.strip()

    if isinstance(translations, list):
        for translation in translations:
            if not isinstance(translation, dict):
                continue
            desc = translation.get("description")
            if isinstance(desc, str) and desc.strip():
                return desc.strip()

    return None


def extract_booked_product_info(
    booking_response: Any, fallback_product_id: int
) -> tuple[int, Optional[str]]:
    """Extract the booked product ID and optional inline name from a booking response."""
    if isinstance(booking_response, dict):
        bookable_product = booking_response.get("bookableProduct")
        if isinstance(bookable_product, dict):
            name = extract_product_name(bookable_product)
            pid = bookable_product.get("id")
            return (pid if _is_valid_int(pid) else fallback_product_id, name)

        bookable_product_id = booking_response.get("bookableProductId")
        if _is_valid_int(bookable_product_id):
            return (bookable_product_id, None)

        bookable_slot = booking_response.get("bookableSlot")
        if isinstance(bookable_slot, dict):
            slot_pid = bookable_slot.get("bookableProductId")
            if _is_valid_int(slot_pid):
                return (slot_pid, None)

    return (fallback_product_id, None)


def offset_slot_date(date: datetime) -> datetime:
    """Offset a slot date and convert to Amsterdam timezone.

    Args:
        date_str: Date string
        date_offset: Date offset

    Returns:
        datetime: Formatted date in Amsterdam timezone
    """
    # Convert to Amsterdam timezone
    if date.tzinfo is None:
        date = date.replace(tzinfo=UTC_TZ)
    return date.astimezone(AMSTERDAM_TZ)


def _to_dict_key(date: datetime) -> str:
    """Convert a datetime to a dict key. Useful for grouping slots by date without timezone."""
    return date.strftime("%Y-%m-%d %H:%M")


def format_slot_date(date: datetime) -> str:
    """Format a slot date.

    Args:
        date: Date

    Returns:
        str: Formatted date
    """
    return date.strftime("%Y-%m-%d %H:%M")


def _parse_ams_date(date: str | datetime) -> datetime:
    """Parse a date string or datetime object and return an Amsterdam timezone datetime.

    Args:
        date: Date string or datetime object

    Returns:
        datetime: Amsterdam timezone datetime
    """
    if isinstance(date, str):
        parsed_date = parse(date, settings={"TIMEZONE": "Europe/Amsterdam"})
        if not parsed_date:
            raise RuntimeError(f"Failed to parse date '{date}'")
        return parsed_date.replace(tzinfo=AMSTERDAM_TZ)
    elif date.tzinfo is None:
        return date.replace(tzinfo=AMSTERDAM_TZ)
    else:
        return date
