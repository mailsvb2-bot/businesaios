export const REASONS={
  sensitive_context:"Деликатная ситуация",explicit_human_request:"Клиент просит человека",
  pricing_exception:"Исключение по цене",repeated_failure:"Повторные неудачные попытки",
  negative_sentiment:"Недовольство клиента",low_confidence:"Недостаточно подтверждённых данных модели",
};
export const PRIORITIES={urgent:"срочный",high:"высокий",normal:"обычный"};
export const SUPPRESSION={
  customer_opt_out:"Клиент отказался от контакта; контакт запрещён.",
  party_or_conversation_inactive:"Обращение или диалог не допускают контакта.",
  operator_review_required:"Нужен ручной разбор до любого контакта.",
  existing_order_requires_billing_truth:"Сначала требуется проверить истинное состояние заказа.",
};
export function validatedEngagementReview(row,context,flags){
  const h=row?.handoff;
  if(!row||row.tenant_id!==context.tenant_id||row.business_id!==context.business_id||
    row.lead_id!==context.lead_id||row.context_fingerprint!==context.context_fingerprint||
    row.followup_queued!==false||row.message_sent!==false||row.operator_handoff_persisted!==false||
    row.manual_approval_required!==true||row.followup_candidate!==false||row.outreach_suppressed!==true||
    !Object.hasOwn(SUPPRESSION,row.suppression_reason)||!Object.hasOwn(REASONS,row.handoff_reason)||
    !Object.hasOwn(PRIORITIES,row.handoff_priority))return null;
  if(flags.customer_opted_out){
    if(row.suppression_reason!=="customer_opt_out"||h!==null)return null;
  }else if(!h||row.suppression_reason==="customer_opt_out"||h.run_id!=="sales:"+context.tenant_id+":"+context.business_id+":"+context.lead_id||
    h.decision_id!==context.context_fingerprint||h.action!=="commercial_sales_review"||h.handoff_state!=="awaiting_operator"||
    h.operator_required!==true||h.approval_required!==true||h.handoff_reason!==row.handoff_reason)return null;
  return row;
}
