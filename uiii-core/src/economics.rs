use std::collections::BTreeMap;
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Reservation { pub maximum: u64, pub committed: Option<u64> }
#[derive(Default)]
pub struct Budget { pub limit: u64, operations: BTreeMap<String,Reservation> }
impl Budget {
    pub fn reserved_or_spent(&self) -> Result<u64,&'static str> {
        self.operations.values().try_fold(0u64,|sum,r| sum.checked_add(r.committed.unwrap_or(r.maximum)).ok_or("overflow"))
    }
    pub fn reserve(&mut self,id: &str,maximum: u64) -> Result<bool,&'static str> {
        if id.is_empty() { return Err("operation_id_required"); }
        if let Some(r)=self.operations.get(id) { return if r.maximum==maximum {Ok(false)} else {Err("operation_conflict")}; }
        if self.reserved_or_spent()?.checked_add(maximum).ok_or("overflow")? > self.limit {return Err("budget_exceeded");}
        self.operations.insert(id.into(),Reservation{maximum,committed:None}); Ok(true)
    }
    pub fn commit(&mut self,id: &str,amount: u64) -> Result<(),&'static str> {
        let r=self.operations.get_mut(id).ok_or("reservation_missing")?;
        if amount>r.maximum {return Err("reservation_exceeded");}
        if r.committed.map_or(false,|old|old!=amount) {return Err("commit_conflict");}
        r.committed=Some(amount); Ok(())
    }
}


/// Arithmetic only. The canonical host owns limits, counters and authorization.
/// # Safety
/// output must point to a writable f64.
#[no_mangle]
pub unsafe extern "C" fn uiii_spend_total_v1(used: f64, estimated: f64, output: *mut f64) -> i32 {
    if output.is_null() || !used.is_finite() || !estimated.is_finite()
        || used < 0.0 || estimated < 0.0 { return 1; }
    let total = used + estimated;
    if !total.is_finite() { return 1; }
    unsafe { output.write(total); }
    0
}

#[cfg(test)]
mod native_tests {
    use super::*;
    #[test]
    fn spend_arithmetic_rejects_negative_and_overflow() {
        let mut result = 0.0;
        assert_eq!(unsafe { uiii_spend_total_v1(1.25, 2.5, &mut result) }, 0);
        assert_eq!(result, 3.75);
        assert_eq!(unsafe { uiii_spend_total_v1(-1.0, 0.0, &mut result) }, 1);
        assert_eq!(unsafe { uiii_spend_total_v1(f64::MAX, f64::MAX, &mut result) }, 1);
    }
}
