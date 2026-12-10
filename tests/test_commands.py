"""Test cases for USC Signal Bot commands."""

import unittest
from datetime import datetime
from typing import List, Tuple
from unittest.mock import AsyncMock, MagicMock, patch

from signalbot import DataMessageContext

from usc_signal_bot.commands import BookTimeslotCommand
from usc_signal_bot.config import BookingMember, USCCreds
from usc_signal_bot.usc import AMSTERDAM_TZ, BookableSlot


def create_test_creds(emails: List[str]) -> USCCreds:
    """Create test credentials with given email addresses."""
    return USCCreds(
        bookingMembers=[BookingMember(username=email, password=f"pass_{email}") for email in emails]
    )


def format_allocation(
    allocation: List[Tuple[BookingMember, List[str]]],
) -> List[Tuple[str, List[str]]]:
    """Format allocation for easier assertion checking."""
    return [(bm.username, members) for bm, members in allocation]


class TestBookingAllocation(unittest.TestCase):
    """Test cases for booking allocation logic."""

    def setUp(self):
        """Set up test cases."""
        self.command = BookTimeslotCommand(
            create_test_creds(["john@usc.nl", "sarah@usc.nl", "mike@usc.nl"])
        )

    def test_single_member_without_credentials(self):
        """Test booking for a single member without credentials."""
        members = ["alice@usc.nl"]
        with self.assertRaises(RuntimeError) as context:
            self._allocate(members, 1)
        self.assertTrue(
            "Not enough authenticated booking members available to book 1 squash courts"
            in str(context.exception),
            "Should raise error when not enough booking members",
        )

    def test_booking_member_uses_own_credentials(self):
        """Test that booking members use their own credentials when possible."""
        members = ["john@usc.nl"]
        allocation = self._allocate(members, 1)
        self.assertEqual(
            allocation,
            [("john@usc.nl", [])],
            "John should book for himself",
        )

    def test_booking_member_book_for_others(self):
        """Test that booking members book for others when possible."""
        members = ["john@usc.nl", "alice@usc.nl"]
        allocation = self._allocate(members, 1)
        self.assertEqual(
            allocation,
            [("john@usc.nl", ["alice@usc.nl"])],
            "John should book for himself and Alice",
        )

    def test_multiple_booking_members(self):
        """Test booking with multiple members who have credentials."""
        members = ["john@usc.nl", "sarah@usc.nl", "mike@usc.nl"]
        allocation = self._allocate(members, 1)
        self.assertEqual(
            allocation,
            [
                ("john@usc.nl", ["sarah@usc.nl", "mike@usc.nl"]),
            ],
            "Three people should end up on one booking, even if they have credentials",
        )

    def test_mixed_booking_scenario(self):
        """Test booking with a mix of members with and without credentials."""
        members = ["john@usc.nl", "alice@usc.nl", "sarah@usc.nl", "bob@usc.nl"]
        allocation = self._allocate(members, 2)
        self.assertEqual(
            allocation,
            [
                ("john@usc.nl", ["alice@usc.nl"]),
                ("sarah@usc.nl", ["bob@usc.nl"]),
            ],
            "Members with credentials should book for themselves and others",
        )

    def test_mixed_booking_scenario_with_one_booking_member(self):
        """Test booking with a mix of members with and without credentials."""
        members = ["alice@usc.nl", "sarah@usc.nl", "bob@usc.nl"]
        allocation = self._allocate(members, 1)
        self.assertEqual(
            allocation,
            [
                ("sarah@usc.nl", ["alice@usc.nl", "bob@usc.nl"]),
            ],
            "Members with credentials should book for themselves and others",
        )

    def test_not_enough_booking_members(self):
        """Test error when there aren't enough booking members."""
        members = ["alice@usc.nl", "bob@usc.nl", "charlie@usc.nl", "dave@usc.nl", "eve@usc.nl"]
        with self.assertRaises(RuntimeError) as context:
            self._allocate(members, 2)
        self.assertTrue(
            "Not enough authenticated booking members available" in str(context.exception),
            "Should raise error when not enough booking members",
        )

    def test_max_players_per_court_should_be_four(self):
        members = ["alice@usc.nl", "bob@usc.nl", "sarah@usc.nl", "henk@usc.nl"]
        allocation = self._allocate(members, 1)
        self.assertEqual(
            allocation,
            [
                ("sarah@usc.nl", ["alice@usc.nl", "bob@usc.nl", "henk@usc.nl"]),
            ],
            "Members with credentials should book for themselves and others",
        )

    def test_players_exeeding_max_players_per_court(self):
        members = ["alice@usc.nl", "bob@usc.nl", "sarah@usc.nl", "henk@usc.nl", "bert@usc.nl"]
        with self.assertRaises(RuntimeError) as context:
            self._allocate(members, 1)
        self.assertTrue(
            "Requested 1 courts, but at least 2 are needed for 5 players" in str(context.exception),
            "Should rause error when too many players per court",
        )

    def test_players_can_book_more_courts_then_needed(self):
        """
        Let's say someone wants 3 courts for 6 players.
        """
        members = [
            "alice@usc.nl",
            "bob@usc.nl",
            "sarah@usc.nl",
            "john@usc.nl",
            "mike@usc.nl",
            "henk@usc.nl",
        ]
        allocation = self._allocate(members, 3)
        self.assertEqual(
            allocation,
            [
                ("john@usc.nl", ["alice@usc.nl"]),
                ("sarah@usc.nl", ["bob@usc.nl"]),
                ("mike@usc.nl", ["henk@usc.nl"]),
            ],
            "Members with credentials should book for themselves and others",
        )

    def _allocate(self, members: List[str], courts: int) -> List[Tuple[str, List[str]]]:
        """Helper method to allocate bookings and format results."""
        return format_allocation(self.command._allocate_bookings(members, courts))


class TestArgumentParsing(unittest.TestCase):
    """Test cases for argument parsing."""

    def setUp(self):
        """Set up test cases."""
        self.command = BookTimeslotCommand(
            create_test_creds(["john@usc.nl", "sarah@usc.nl", "mike@usc.nl"])
        )

    def test_basic_booking_command(self):
        """Test parsing a basic booking command."""
        args = self.command._parse_args("book 1 2024-03-20 18:00 john@usc.nl alice@usc.nl")
        self.assertIsNotNone(args, "Arguments should be parsed successfully")
        self.assertFalse(args.dry_run)  # type: ignore
        self.assertEqual(args.courts, 1)  # type: ignore
        self.assertEqual(args.date, "2024-03-20")  # type: ignore
        self.assertEqual(args.time, "18:00")  # type: ignore
        self.assertEqual(args.members, ["john@usc.nl", "alice@usc.nl"])  # type: ignore

    def test_dry_run_flag(self):
        """Test parsing a command with dry-run flag."""
        args = self.command._parse_args("book --dry-run 1 2024-03-20 18:00 john@usc.nl")
        self.assertIsNotNone(args, "Arguments should be parsed successfully")
        self.assertTrue(args.dry_run)  # type: ignore
        self.assertEqual(args.date, "2024-03-20")  # type: ignore
        self.assertEqual(args.time, "18:00")  # type: ignore
        self.assertEqual(args.members, ["john@usc.nl"])  # type: ignore

    def test_help_request(self):
        """Test help request returns None."""
        self.assertIsNone(self.command._parse_args("book --help"))
        self.assertIsNone(self.command._parse_args("book -h"))

    def test_invalid_command(self):
        """Test invalid command raises error."""
        with self.assertRaises(RuntimeError):
            self.command._parse_args("book")  # Missing required arguments

    def test_quoted_emails(self):
        """Test handling of quoted email addresses."""
        args = self.command._parse_args(
            'book 1 2024-03-20 18:00 "john@usc.nl" "user with spaces@usc.nl"'
        )
        self.assertIsNotNone(args, "Arguments should be parsed successfully")
        self.assertEqual(args.members, ["john@usc.nl", "user with spaces@usc.nl"])  # type: ignore


@patch("usc_signal_bot.commands.parse")
class TestBookingCommand(unittest.IsolatedAsyncioTestCase):
    """Test cases for the booking command handler."""

    def setUp(self):
        """Set up test cases."""
        self.command = BookTimeslotCommand(
            create_test_creds(["john@usc.nl", "sarah@usc.nl", "mike@usc.nl"])
        )
        self.context = MagicMock(spec=DataMessageContext)
        self.context.message = MagicMock()
        self.context.send = AsyncMock()
        self.start_dt = datetime(2024, 3, 20, 18, 0, tzinfo=AMSTERDAM_TZ)
        self.end_dt = datetime(2024, 3, 20, 18, 45, tzinfo=AMSTERDAM_TZ)

    def _make_slot(self, bookable_product_id: int) -> BookableSlot:
        return BookableSlot(
            startDate=self.start_dt,
            endDate=self.end_dt,
            isAvailable=True,
            linkedProductId=4637,
            bookableProductId=bookable_product_id,
        )

    def _make_mock_client(self) -> AsyncMock:
        mock_client = AsyncMock()
        mock_client.create_booking_data = MagicMock()
        return mock_client

    async def test_help_message(self, mock_parse):
        """Test help message is shown."""
        self.context.message.text = "book --help"
        await self.command.handle_data_message(self.context)
        self.context.send.assert_called_once()
        help_text = self.context.send.call_args.args[0].text
        self.assertIn("Book a timeslot at USC", help_text)

    @patch("usc_signal_bot.commands.USCClient")
    async def test_dry_run_booking(self, mock_usc_client, mock_parse):
        """Test dry run booking shows what would be booked including lane."""
        mock_parse.return_value = self.start_dt
        mock_client = self._make_mock_client()
        mock_usc_client.return_value = mock_client
        mock_client.get_slots_for_booking.return_value = [self._make_slot(45)]
        mock_client.get_member.return_value = MagicMock(id=123)
        mock_client.get_product_names.return_value = {45: "Squash court 1"}

        self.context.message.text = "book --dry-run 1 2024-03-20 18:00 john@usc.nl alice@usc.nl"
        await self.command.handle_data_message(self.context)

        self.context.send.assert_called_once()
        response = self.context.send.call_args.args[0].text
        self.assertIn("[DRY RUN]", response)
        self.assertIn("Would book slot", response)
        self.assertIn("**Squash court 1**", response)
        mock_client.book_slot.assert_not_called()

    @patch("usc_signal_bot.commands.USCClient")
    async def test_actual_booking(self, mock_usc_client, mock_parse):
        """Test actual booking makes the API call and reports reserved lane."""
        mock_parse.return_value = self.start_dt
        mock_client = self._make_mock_client()
        mock_usc_client.return_value = mock_client
        mock_client.get_slots_for_booking.return_value = [self._make_slot(45)]
        mock_client.get_member.return_value = MagicMock(id=123)
        mock_client.book_slot.return_value = {"id": 999}
        mock_client.get_product_names.return_value = {45: "Squash court 1"}

        self.context.message.text = "book 1 2024-03-20 18:00 john@usc.nl alice@usc.nl"
        await self.command.handle_data_message(self.context)

        self.context.send.assert_called_once()
        response = self.context.send.call_args.args[0].text
        self.assertNotIn("[DRY RUN]", response)
        self.assertIn("Booking successful on **Squash court 1**", response)
        self.assertIn("john@usc.nl for members alice@usc.nl", response)
        mock_client.book_slot.assert_called_once()
        mock_client.get_product_names.assert_awaited_once_with([45])

    @patch("usc_signal_bot.commands.USCClient")
    async def test_multi_court_booking_reports_all_lanes(self, mock_usc_client, mock_parse):
        """Test booking multiple courts reports each reserved lane on its line."""
        mock_parse.return_value = self.start_dt
        mock_client = self._make_mock_client()
        mock_usc_client.return_value = mock_client
        mock_client.get_slots_for_booking.return_value = [
            self._make_slot(45),
            self._make_slot(46),
        ]
        mock_client.get_member.return_value = MagicMock(id=123)
        mock_client.book_slot.return_value = {"id": 999}
        mock_client.get_product_names.return_value = {
            45: "Squash court 1",
            46: "Squash court 2",
        }

        self.context.message.text = (
            "book 2 2024-03-20 18:00 john@usc.nl alice@usc.nl sarah@usc.nl bob@usc.nl"
        )
        await self.command.handle_data_message(self.context)

        response = self.context.send.call_args.args[0].text
        lines = response.splitlines()
        self.assertEqual(len(lines), 3)
        self.assertIn("Booking successful on **Squash court 1** with john@usc.nl", lines[1])
        self.assertIn("Booking successful on **Squash court 2** with sarah@usc.nl", lines[2])
        mock_client.get_product_names.assert_awaited_once_with([45, 46])

    @patch("usc_signal_bot.commands.USCClient")
    async def test_partial_failure_only_reports_lane_for_success(self, mock_usc_client, mock_parse):
        """Test partial failure omits lane on failed booking and only looks up succeeded lanes."""
        mock_parse.return_value = self.start_dt
        slot_client = self._make_mock_client()
        slot_client.get_slots_for_booking.return_value = [
            self._make_slot(45),
            self._make_slot(46),
        ]
        slot_client.get_product_names.return_value = {45: "Squash court 1"}

        booking_client_ok = self._make_mock_client()
        booking_client_ok.get_member.return_value = MagicMock(id=123)
        booking_client_ok.book_slot.return_value = {"id": 1}

        booking_client_fail = self._make_mock_client()
        booking_client_fail.get_member.return_value = MagicMock(id=456)
        booking_client_fail.book_slot.side_effect = RuntimeError("Court already taken")

        mock_usc_client.side_effect = [slot_client, booking_client_ok, booking_client_fail]

        self.context.message.text = (
            "book 2 2024-03-20 18:00 john@usc.nl alice@usc.nl sarah@usc.nl bob@usc.nl"
        )
        await self.command.handle_data_message(self.context)

        response = self.context.send.call_args.args[0].text
        lines = response.splitlines()
        self.assertIn("Booking successful on **Squash court 1** with john@usc.nl", lines[1])
        self.assertIn("Booking failed with sarah@usc.nl: Court already taken", lines[2])
        self.assertNotIn("Squash court 2", response)
        slot_client.get_product_names.assert_awaited_once_with([45])

    @patch("usc_signal_bot.commands.USCClient")
    async def test_lane_lookup_failure_falls_back_to_court_id(self, mock_usc_client, mock_parse):
        """Test lane lookup failure still confirms booking with court ID fallback."""
        mock_parse.return_value = self.start_dt
        mock_client = self._make_mock_client()
        mock_usc_client.return_value = mock_client
        mock_client.get_slots_for_booking.return_value = [self._make_slot(45)]
        mock_client.get_member.return_value = MagicMock(id=123)
        mock_client.book_slot.return_value = {"id": 999}
        mock_client.get_product_names.side_effect = RuntimeError("API timeout")

        self.context.message.text = "book 1 2024-03-20 18:00 john@usc.nl alice@usc.nl"
        await self.command.handle_data_message(self.context)

        response = self.context.send.call_args.args[0].text
        self.assertIn("Booking successful on **court #45** with john@usc.nl", response)

    @patch("usc_signal_bot.commands.USCClient")
    async def test_book_slot_response_overrides_lane(self, mock_usc_client, mock_parse):
        """Test server-returned bookableProductId or inline bookableProduct is preferred."""
        mock_parse.return_value = self.start_dt
        mock_client = self._make_mock_client()
        mock_usc_client.return_value = mock_client
        mock_client.get_slots_for_booking.return_value = [self._make_slot(45)]
        mock_client.get_member.return_value = MagicMock(id=123)
        mock_client.book_slot.return_value = {"bookableProductId": 47}
        mock_client.get_product_names.return_value = {47: "Squash court 3"}

        self.context.message.text = "book 1 2024-03-20 18:00 john@usc.nl alice@usc.nl"
        await self.command.handle_data_message(self.context)

        response = self.context.send.call_args.args[0].text
        self.assertIn("Booking successful on **Squash court 3**", response)
        mock_client.get_product_names.assert_awaited_once_with([47])

        # Now test inline bookableProduct skips extra lookup
        self.context.send.reset_mock()
        mock_client.get_product_names.reset_mock()
        mock_client.book_slot.return_value = {
            "bookableProduct": {
                "id": 48,
                "description": "UvM Squash 4",
                "translations": [{"language": "en", "description": "Squash court 4"}],
            }
        }

        await self.command.handle_data_message(self.context)

        response = self.context.send.call_args.args[0].text
        self.assertIn("Booking successful on **Squash court 4**", response)
        mock_client.get_product_names.assert_not_called()

    @patch("usc_signal_bot.commands.USCClient")
    async def test_solo_booking_omits_empty_members_clause(self, mock_usc_client, mock_parse):
        """Test booking for only the booking member omits empty 'for members' suffix."""
        mock_parse.return_value = self.start_dt
        mock_client = self._make_mock_client()
        mock_usc_client.return_value = mock_client
        mock_client.get_slots_for_booking.return_value = [self._make_slot(45)]
        mock_client.get_member.return_value = MagicMock(id=123)
        mock_client.book_slot.return_value = {"id": 999}
        mock_client.get_product_names.return_value = {45: "Squash court 1"}

        self.context.message.text = "book 1 2024-03-20 18:00 john@usc.nl"
        await self.command.handle_data_message(self.context)

        response = self.context.send.call_args.args[0].text
        self.assertIn("Booking successful on **Squash court 1** with john@usc.nl", response)
        self.assertNotIn("for members", response)


if __name__ == "__main__":
    unittest.main()
