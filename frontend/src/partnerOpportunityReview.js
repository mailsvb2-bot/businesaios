const MEASURES=["fit","relevance","audience_quality","contactability","collaboration","risk"];
export const REASONS={strong_audience_overlap:"Пересечение заявленных тем аудитории",recent_topic_available:"Указана актуальная тема",direct_competitor:"Прямой конкурент",first_contact_not_authorized:"Разрешение на первый контакт не установлено",contact_basis_verified:"Указано основание контакта"};
const validScore=n=>typeof n==="number"&&Number.isFinite(n)&&n>=0&&n<=100;
export const publicLink=value=>{
  if(typeof value!=="string"||!value||value.length>2000||/[\u0000-\u0020]/.test(value))return false;
  try {const u=new URL(value);return u.protocol==="https:"&&!!u.hostname&&!u.username&&!u.password&&!u.search&&!u.hash;}catch{return false;}
};
export const terms=value=>[...new Set(value.split(",").map(x=>x.trim()).filter(Boolean))];
export const validTerms=xs=>Array.isArray(xs)&&xs.length>0&&xs.length<=48&&xs.every(x=>typeof x==="string"&&x.length<=100&&!/[\x00-\x1f]/.test(x));
export function candidatePayload(row){
  const partner_id=row.partner_id.trim(),name=row.name.trim(),topics=terms(row.topics),followers=row.followers===""?null:Number(row.followers);
  if(!partner_id||partner_id.length>240||!name||name.length>240||!validTerms(topics)||
    /[\x00-\x1f]/.test(partner_id+name)||row.followers!==""&&!/^\d{1,10}$/.test(row.followers)||
    followers!==null&&(!Number.isSafeInteger(followers)||followers<0||followers>1000000000)||
    !publicLink(row.source_url)||row.contact_value!==""&&!publicLink(row.contact_value))return null;
  return {partner_id,name,topics,followers,source_url:row.source_url,contact_basis:row.contact_value?"public_business_contact":"unknown",
    contact_value:row.contact_value,competitor:row.competitor};
}
const exactScope=(value,tenant,business)=>value?.tenant_id===tenant&&value.business_id===business&&value.advisory_only===true&&value.outbound_sent===false;
export function validatePartnerRanking(value,tenant,business,candidates){
  if(!exactScope(value,tenant,business)||!Array.isArray(value.ranking)||value.ranking.length!==candidates.length)return null;
  const byId=new Map(candidates.map(x=>[x.partner_id,x]));
  if(byId.size!==candidates.length||new Set(value.ranking.map(x=>x?.partner_id)).size!==candidates.length)return null;
  if(value.ranking.some((r,i)=>{
    const candidate=byId.get(r?.partner_id);
    return !candidate||!MEASURES.every(k=>validScore(r[k]))||!Array.isArray(r.reasons)||
      r.reasons.some(reason=>!Object.hasOwn(REASONS,reason)||reason==="contact_basis_verified")||
      new Set(r.reasons).size!==r.reasons.length||!r.reasons.includes("first_contact_not_authorized")||
      r.reasons.includes("direct_competitor")!==candidate.competitor||r.eligible_for_automatic_contact!==false||
      r.eligible_for_manual_review!==Boolean(candidate.contact_value&&!candidate.competitor)||
      i>0&&value.ranking[i-1].fit<r.fit;
  }))return null;
  return value.ranking;
}
// Only an uncertain or temporary transport failure permits a new explicit
// read-only preparation request. Invalid or definitive signed replies do not.
export function partnerPreparationRetryable(reason){
  const status=reason?.httpStatus;
  return status===undefined||status===0||status===408||status===429||
    Number.isInteger(status)&&status>=500&&status<=599;
}
export function validatePartnerProposal(value,tenant,business,partnerId){
  const p=value?.proposal;
  if(!exactScope(value,tenant,business)||p?.business_id!==business||p.partner_id!==partnerId||
    p.requires_human_approval!==true||typeof p.outreach_draft!=="string"||!p.outreach_draft||
    p.outreach_draft.length>3000||typeof p.joint_content_draft!=="string"||!p.joint_content_draft||
    p.joint_content_draft.length>4000)return null;
  return p;
}
