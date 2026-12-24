from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field


@dataclass(frozen=True)
class CrmAdvanceStageAction:
    action_type: str = 'crm.advance_stage'
    payload: Mapping[str, object] = field(default_factory=dict)

@dataclass(frozen=True)
class CrmAppendNoteAction:
    action_type: str = 'crm.append_note'
    payload: Mapping[str, object] = field(default_factory=dict)

@dataclass(frozen=True)
class CrmArchiveRecordAction:
    action_type: str = 'crm.archive_record'
    payload: Mapping[str, object] = field(default_factory=dict)

@dataclass(frozen=True)
class CrmConnectAction:
    action_type: str = 'crm.connect'
    payload: Mapping[str, object] = field(default_factory=dict)

@dataclass(frozen=True)
class CrmCreatePipelineAction:
    action_type: str = 'crm.create_pipeline'
    payload: Mapping[str, object] = field(default_factory=dict)

@dataclass(frozen=True)
class CrmRefreshConnectionAction:
    action_type: str = 'crm.refresh_connection'
    payload: Mapping[str, object] = field(default_factory=dict)

@dataclass(frozen=True)
class CrmSyncPipelineAction:
    action_type: str = 'crm.sync_pipeline'
    payload: Mapping[str, object] = field(default_factory=dict)

@dataclass(frozen=True)
class CrmUpsertContactAction:
    action_type: str = 'crm.upsert_contact'
    payload: Mapping[str, object] = field(default_factory=dict)

@dataclass(frozen=True)
class CrmUpsertDealAction:
    action_type: str = 'crm.upsert_deal'
    payload: Mapping[str, object] = field(default_factory=dict)

@dataclass(frozen=True)
class CrmUpsertLeadAction:
    action_type: str = 'crm.upsert_lead'
    payload: Mapping[str, object] = field(default_factory=dict)

__all__ = [
    'CrmAdvanceStageAction','CrmAppendNoteAction','CrmArchiveRecordAction','CrmConnectAction',
    'CrmCreatePipelineAction','CrmRefreshConnectionAction','CrmSyncPipelineAction',
    'CrmUpsertContactAction','CrmUpsertDealAction','CrmUpsertLeadAction',
]
