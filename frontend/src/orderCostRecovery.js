// The server remains the sole owner of the classification. This local state only
// decides whether a previously approved exact command can be replayed.
export function classifyCostAttempt(attempt,row){
  const statement=row?.owner_cost_statement;
  if(!statement||row.tenant_id!==attempt.tenantId||row.business_id!==attempt.businessId||
    row.chain?.conversion!==attempt.orderId||statement.action?.actor_id!==attempt.actor||
    statement.anchor!==attempt.anchor||row.verified!==attempt.verified||row.current_payment_eligible!==attempt.eligible)
    return "conflict";
  if(statement.statement_decision_id==="api-command:"+attempt.tenantId+":"+attempt.key)
    return statement.current?"confirmed":"conflict";
  if(statement.statement_id!==attempt.expectedStatementId||statement.current!==attempt.initialCurrent)
    return "conflict";
  // A referenced record may disappear while an ACK is missing (voided or
  // allocated elsewhere). Never replay an approval against changed evidence.
  const records=statement.expense_selection===undefined?statement.available_expenses:statement.expense_selection;
  if(!Array.isArray(records)||new Set(records.map(e=>e?.expense_id)).size!==records.length||records.some(e=>!e?.expense_id))return "conflict";
  const refs=new Map(records.map(e=>[e.expense_id,e]));
  if(statement.expense_selection!==undefined && records.some(e=>!attempt.availableRefs.some(x=>x.expense_id===e.expense_id)))return "conflict";
  for(const entry of attempt.availableRefs){
    const live=refs.get(entry.expense_id);
    if(!live||live.category!==entry.category||live.currency!==entry.currency||live.amount!==entry.amount)return "conflict";
  }
  return "retry";
}
