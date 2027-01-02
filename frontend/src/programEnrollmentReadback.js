/** The enrollment owner stores an immutable awaiting-delivery receipt; progress has separate evidence. */
export const validProgramEnrollment = (row, program, customer) => row?.tenant_id === program.tenant_id && row?.business_id === program.business_id &&
  row?.program_id === program.id && typeof row.id === "string" && !!row.id && row.customer_id === customer &&
  typeof customer === "string" && !!customer && Number.isSafeInteger(row.enrolled_at_ms) && row.enrolled_at_ms > 0 &&
  row.status === "awaiting_delivery" && Array.isArray(program.lessons) && Array.isArray(row.progress) && row.progress.length === program.lessons.length &&
  row.progress.every((item, index) => item?.position === program.lessons[index].position && item.status === "pending");

export const validProgramEnrollmentList = (rows, program) => Array.isArray(rows) &&
  rows.every(row => validProgramEnrollment(row, program, row?.customer_id)) &&
  new Set(rows.map(row => row.customer_id)).size === rows.length && new Set(rows.map(row => row.id)).size === rows.length;
