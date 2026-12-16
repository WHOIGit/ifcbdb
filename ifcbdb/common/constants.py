from enum import Enum

class TeamRoles(Enum):
    CAPTAIN = 1
    MANAGER = 2
    USER = 3

# Values for this enum should map to their environment variable names
class Features(Enum):
    TEAMS = "Teams"
    DASHBOARD_API = "DashboardApi"
    EMBARGOES = "Embargoes"


class BinManagementActions(Enum):
    SKIP_BINS = "skip-bins"
    UNSKIP_BINS = "unskip-bins"
    ASSIGN_DATASET = "assign-dataset"
    UNASSIGN_DATASET = "unassign-dataset"

# Metadata column names
BIN_ID_COLUMNS = ['id','pid','lid','bin','bin_id','sample','sample_id','filename']
ADD_DATASET_COLUMNS = ['add_dataset', 'adddataset']
REMOVE_DATASET_COLUMNS = ['remove_dataset', 'removedataset', 'delete_dataset', 'deletedataset']

class BinManagementDatasetFilters(Enum):
    UNASSIGNED = "__unassigned__"

class BinManagementTeamFilters(Enum):
    UNASSIGNED = "__unassigned__"

# Embargo basis options for datasets. A dataset's offset in days (Dataset.embargo_offset_days) is
#   measured from one of these dates when a bin's embargo date is computed at accession time
EMBARGO_BASIS_SAMPLE = "sample"
EMBARGO_BASIS_ACCESSION = "accession"
EMBARGO_BASIS_CHOICES = [
    (EMBARGO_BASIS_SAMPLE, "Sample date"),
    (EMBARGO_BASIS_ACCESSION, "Accession date"),
]