"""Surgical in-place editing of per-ECU PID YAML files.

Split by concern into a package:
  * :mod:`._text`  — shared block-location + field-mutation primitives + the
    YAML re-parse/rollback safety wrapper
  * :mod:`.promote` — promoting an iocontrol discovery into a curated entry
  * :mod:`.hits`   — scanner-section editors (routines / iocontrol_discoveries /
    sessions)
  * :mod:`.params` — parameter / PID editors (the RE workflow)
  * :mod:`.ecu_fields` — an ECU's own identity, can_bus, iocontrol_scan_ranges, wake and isotp
  * :mod:`.research` — the ``research:`` backlog editors
  * :mod:`.support_map` — the per-PID ``support_map:`` declaration editor
  * :mod:`.acquisition` — answering states, monitor scheduling and snapshot-only PID fields
  * :mod:`.defaults` — PID-level defaults for parameter fields and hoisting them out of parameters
  * :mod:`.categories` — the one-time ``ha_class`` → ``category`` migration

The full public API is re-exported here so callers that
``from canair.yaml_edit.pids import …`` are unaffected by the split.

Belongs: the editors for a per-ECU file: parameters, PIDs, scanner hits, research, defaults.
Not here: the generic write path (``yaml_edit.commit``) and the ``canair pids`` parser.
Imports: ``yaml_edit`` helpers, the definition packages and ``core``.
"""

from canair.yaml_edit.pids.acquisition import set_monitor_once, set_pid_states, set_snapshot_only
from canair.yaml_edit.pids.categories import Migrated, migrate_categories
from canair.yaml_edit.pids.defaults import Hoisted, hoist_defaults, set_pid_defaults
from canair.yaml_edit.pids.ecu_fields import (
    remove_identity_field,
    set_can_bus,
    set_ecu_isotp,
    set_identity_field,
    set_iocontrol_scan_ranges,
    set_wake,
)
from canair.yaml_edit.pids.hits import (
    EDITABLE_FIELDS,
    IOCONTROL_FIELDS,
    append_iocontrol_discoveries_block,
    append_routines_block,
    append_sessions_block,
    update_iocontrol_field,
    update_routines_field,
)
from canair.yaml_edit.pids.params import (
    REMOVABLE_PARAM_FIELDS,
    add_pid,
    delete_parameter,
    delete_pid,
    rename_parameter,
    rename_pid,
    set_param_field,
    set_pid_notes,
    set_pid_period,
    set_pid_status,
    set_pid_variable_length,
    set_response_frames,
    upsert_parameter,
)
from canair.yaml_edit.pids.promote import promote_discovery
from canair.yaml_edit.pids.research import (
    RESEARCH_TEXT_FIELDS,
    add_research_entry,
    delete_research_entry,
    set_research_capture_protocol,
    set_research_notes,
    set_research_result,
    set_research_status,
    set_research_text,
)
from canair.yaml_edit.pids.sensitive import set_sensitive
from canair.yaml_edit.pids.support_map import set_support_map
from canair.yaml_edit.text import PidsEditError, find_ecu_file

__all__ = [
    "EDITABLE_FIELDS",
    "IOCONTROL_FIELDS",
    "REMOVABLE_PARAM_FIELDS",
    "RESEARCH_TEXT_FIELDS",
    "Hoisted",
    "Migrated",
    "PidsEditError",
    "add_pid",
    "add_research_entry",
    "append_iocontrol_discoveries_block",
    "append_routines_block",
    "append_sessions_block",
    "delete_parameter",
    "delete_pid",
    "delete_research_entry",
    "find_ecu_file",
    "hoist_defaults",
    "migrate_categories",
    "promote_discovery",
    "remove_identity_field",
    "rename_parameter",
    "rename_pid",
    "set_can_bus",
    "set_ecu_isotp",
    "set_identity_field",
    "set_iocontrol_scan_ranges",
    "set_monitor_once",
    "set_param_field",
    "set_pid_defaults",
    "set_pid_notes",
    "set_pid_period",
    "set_pid_states",
    "set_pid_status",
    "set_pid_variable_length",
    "set_research_capture_protocol",
    "set_research_notes",
    "set_research_result",
    "set_research_status",
    "set_research_text",
    "set_response_frames",
    "set_sensitive",
    "set_snapshot_only",
    "set_support_map",
    "set_wake",
    "update_iocontrol_field",
    "update_routines_field",
    "upsert_parameter",
]
