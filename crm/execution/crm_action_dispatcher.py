from __future__ import annotations

from crm.actions import (
    CrmAppendNoteAction,
    CrmCreatePipelineAction,
    CrmUpsertContactAction,
    CrmUpsertDealAction,
    CrmUpsertLeadAction,
)


class CrmActionDispatcher:
    def dispatch(self, action) -> str:
        if isinstance(action, CrmCreatePipelineAction):
            return 'pipeline'
        if isinstance(action, CrmUpsertLeadAction):
            return 'lead'
        if isinstance(action, CrmUpsertContactAction):
            return 'contact'
        if isinstance(action, CrmUpsertDealAction):
            return 'deal'
        if isinstance(action, CrmAppendNoteAction):
            return 'note'
        raise TypeError(f'Unsupported CRM action: {type(action)!r}')
