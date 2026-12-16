from datetime import timedelta

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from waffle.testutils import override_switch

from .accession import Accession, BinAccessionError
from .models import Dataset, Instrument
from common.constants import EMBARGO_BASIS_SAMPLE


class _FakeFileset:
    adc_path = "/tmp/fake.adc"


class _FakePid:
    def __init__(self, timestamp):
        self.timestamp = timestamp


class _FakeIfcbBin:
    # Minimal stand-in for a pyifcb bin; _get_or_create_bin only reads pid.timestamp and
    #   fileset.adc_path
    def __init__(self, timestamp):
        self.pid = _FakePid(timestamp)
        self.fileset = _FakeFileset()


class EmbargoTestMixin:
    # Shared setup for the embargo test classes; creates a dataset with an embargo offset, one
    #   without, and an instrument for accession
    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_user("admin", password="pw", is_superuser=True)
        self.instrument = Instrument.objects.create(number=99)
        self.embargoed_dataset = Dataset.objects.create(
            name="embargoed", title="Embargoed", embargo_offset_days=30)
        self.open_dataset = Dataset.objects.create(name="open", title="Open")

    def _accession(self, dataset, pid, timestamp=None):
        # Create the bin the same way production does (via the accession code under test), then
        #   clear the skip flag the way _process_bins does once accession completes
        bin, created = Accession(dataset)._get_or_create_bin(pid, _FakeIfcbBin(timestamp or timezone.now()), self.instrument, None)
        bin.skip = False
        bin.save()
        return bin, created



@override_switch("Embargoes", active=True)
class EmbargoAccessionTests(EmbargoTestMixin, TestCase):
    def test_accession_computes_embargo_date_from_offset(self):
        # The dataset stores a day offset and a basis; the bin's embargo date is computed and stored
        #   per bin at accession time. The default basis is the accession date
        bin, created = self._accession(self.embargoed_dataset, "D20260101T000003_IFCB99")
        self.assertTrue(created)
        self.assertEqual(bin.embargo_date, timezone.now().date() + timedelta(days=30))

        # The sample basis measures from the bin's sample time instead
        sample_time = timezone.now() - timedelta(days=10)
        sample_dataset = Dataset.objects.create(
            name="sample-basis", title="Sample Basis",
            embargo_offset_days=14, embargo_basis=EMBARGO_BASIS_SAMPLE)
        bin, created = self._accession(sample_dataset, "D20260101T000004_IFCB99", timestamp=sample_time)
        self.assertTrue(created)
        self.assertEqual(bin.embargo_date, sample_time.date() + timedelta(days=14))

        # No offset means no embargo
        bin, created = self._accession(self.open_dataset, "D20260101T000005_IFCB99")
        self.assertTrue(created)
        self.assertIsNone(bin.embargo_date)
        self.assertIsNone(self.open_dataset.embargo_basis)

    def test_embargo_date_is_only_set_at_first_accession(self):
        # "First set wins": a bin first accessioned without an embargo keeps its (empty) date even
        #   when later accessioned into a dataset that has an embargo offset
        bin, _ = self._accession(self.open_dataset, "D20260101T000006_IFCB99")

        Accession(self.embargoed_dataset)._get_or_create_bin(
            "D20260101T000006_IFCB99", _FakeIfcbBin(timezone.now()), self.instrument, None)

        bin.refresh_from_db()
        self.assertIsNone(bin.embargo_date)

    def test_embargoed_bin_cannot_be_accessioned_into_second_dataset(self):
        # An embargoed bin is exclusive to the dataset it was first accessioned into: accessioning
        #   it into a second dataset errors out and the bin is not added
        bin, _ = self._accession(self.embargoed_dataset, "D20260101T000007_IFCB99")
        self.assertIsNotNone(bin.embargo_date)

        second_dataset = Dataset.objects.create(name="second", title="Second")
        with self.assertRaises(BinAccessionError):
            Accession(second_dataset)._get_or_create_bin(
                "D20260101T000007_IFCB99", _FakeIfcbBin(timezone.now()), self.instrument, None)

        self.assertFalse(second_dataset.bins.filter(pid=bin.pid).exists())

        # Re-accession into the dataset the bin already belongs to is still allowed (re-sync)
        Accession(self.embargoed_dataset)._get_or_create_bin(
            "D20260101T000007_IFCB99", _FakeIfcbBin(timezone.now()), self.instrument, None)
        bin.refresh_from_db()
        self.assertEqual(bin.embargo_date, timezone.now().date() + timedelta(days=30))

    def test_dataset_embargo_change_does_not_retroactively_embargo(self):
        # A dataset embargo set after bins were ingested does not apply to those bins
        bin, _ = self._accession(self.open_dataset, "D20260101T000008_IFCB99")
        self.assertIsNone(bin.embargo_date)

        self.open_dataset.embargo_offset_days = 30
        self.open_dataset.save()

        bin.refresh_from_db()
        self.assertIsNone(bin.embargo_date)
