use crate::{Knowledge, Scope};
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct OfferKey { pub variant: String, pub condition: String, pub currency: String, pub unit: String,
    pub region: String, pub terms: String }
#[derive(Clone, Debug)]
pub struct Offer { pub scope: Scope, pub key: OfferKey, pub amount_minor: i64, pub observed_at: i64,
    pub evidence: String, pub stock: Option<u64>, pub knowledge: Knowledge }
pub fn price_delta(a: &Offer,b: &Offer) -> Result<i64,&'static str> {
    if a.scope != b.scope || a.key != b.key { return Err("not_comparable"); }
    if a.evidence.is_empty() || b.evidence.is_empty() || a.amount_minor < 0 || b.amount_minor < 0
        || b.observed_at <= a.observed_at || a.knowledge != Knowledge::Observed || b.knowledge != Knowledge::Observed {
        return Err("invalid_observation");
    }
    amount_delta(a.amount_minor, b.amount_minor)
}
#[derive(Clone, Debug)]
pub struct Calibration { pub samples: usize, pub brier: Option<f64>, pub expected_calibration_error: Option<f64> }
pub fn calibrate(rows: &[(f64,bool)], bins: usize) -> Result<Calibration,&'static str> {
    if bins == 0 || bins > 100 || rows.iter().any(|(p,_)| !p.is_finite() || *p < 0. || *p > 1.) { return Err("invalid_calibration"); }
    if rows.is_empty() { return Ok(Calibration{samples:0,brier:None,expected_calibration_error:None}); }
    let mut counts=vec![0usize;bins]; let mut predicted=vec![0.;bins]; let mut actual=vec![0.;bins]; let mut sum=0.;
    for (p,y) in rows { let target=if *y {1.} else {0.}; let i=((*p*bins as f64) as usize).min(bins-1);
        counts[i]+=1; predicted[i]+=p; actual[i]+=target; sum+=(p-target).powi(2); }
    let mut ece=0.; for i in 0..bins { if counts[i]>0 { ece+=(predicted[i]-actual[i]).abs()/rows.len() as f64; } }
    Ok(Calibration{samples:rows.len(),brier:Some(sum/rows.len() as f64),expected_calibration_error:Some(ece)})
}
/// Descriptive difference only; assignment validity/confounding must be evaluated separately.
pub fn outcome_difference(treatment: &[f64], control: &[f64]) -> Result<f64,&'static str> {
    if treatment.is_empty() || control.is_empty() || treatment.iter().chain(control).any(|v| !v.is_finite()) {
        return Err("insufficient_valid_outcomes"); }
    Ok(treatment.iter().sum::<f64>()/treatment.len() as f64 - control.iter().sum::<f64>()/control.len() as f64)
}


/// Stable C ABI for the canonical host's Brier calculation.
/// The host retains outcome identity, validation, binning and evidence ownership.
/// # Safety
/// Both input pointers must reference n initialized f64 values; output must be writable.
#[no_mangle]
pub unsafe extern "C" fn uiii_brier_v1(
    probabilities: *const f64, outcomes: *const f64, n: usize, output: *mut f64,
) -> i32 {
    if n == 0 || n > 1_000_000 || probabilities.is_null() || outcomes.is_null() || output.is_null() {
        return 1;
    }
    let p = unsafe { std::slice::from_raw_parts(probabilities, n) };
    let y = unsafe { std::slice::from_raw_parts(outcomes, n) };
    if y.iter().any(|v| *v != 0.0 && *v != 1.0) {
        return 1;
    }
    let rows: Vec<_> = p.iter().zip(y).map(|(p, y)| (*p, *y == 1.0)).collect();
    match calibrate(&rows, 1) {
        Ok(result) => match result.brier {
            Some(value) => { unsafe { output.write(value) }; 0 }
            None => 1,
        },
        Err(_) => 1,
    }
}

#[cfg(test)]
mod native_tests {
    use super::*;
    #[test]
    fn native_brier_matches_core_and_rejects_bad_input() {
        let p = [0.0, 0.5, 1.0];
        let y = [0.0, 1.0, 1.0];
        let mut result = -1.0;
        assert_eq!(unsafe { uiii_brier_v1(p.as_ptr(), y.as_ptr(), 3, &mut result) }, 0);
        assert!((result - 0.25 / 3.0).abs() < 1e-14);
        assert_eq!(unsafe { uiii_brier_v1(p.as_ptr(), y.as_ptr(), 0, &mut result) }, 1);
    }
}


/// Checked subtraction for exact, host-normalized nonnegative price units.
pub fn amount_delta(before: i64, after: i64) -> Result<i64, &'static str> {
    if before < 0 || after < 0 { return Err("invalid_amount"); }
    after.checked_sub(before).ok_or("arithmetic_overflow")
}

/// # Safety
/// output must point to a writable i64.
#[no_mangle]
pub unsafe extern "C" fn uiii_amount_delta_v1(before: i64, after: i64, output: *mut i64) -> i32 {
    if output.is_null() { return 1; }
    match amount_delta(before, after) {
        Ok(value) => { unsafe { output.write(value) }; 0 }
        Err(_) => 1,
    }
}

/// Descriptive trend only, with no identity, policy or persistence authority.
/// # Safety
/// values must reference n initialized f64 values; output must hold two f64 values.
#[no_mangle]
pub unsafe extern "C" fn uiii_trend_v1(values: *const f64, n: usize, output: *mut f64) -> i32 {
    if n == 0 || n > 1_000_000 || values.is_null() || output.is_null() { return 1; }
    let xs = unsafe { std::slice::from_raw_parts(values, n) };
    if xs.iter().any(|x| !x.is_finite()) { return 1; }
    let mean = xs.iter().sum::<f64>() / n as f64;
    let variance = xs.iter().map(|x| (x - mean).powi(2)).sum::<f64>() / n as f64;
    let slope = if n == 1 { 0.0 } else { (xs[n - 1] - xs[0]) / (n - 1) as f64 };
    let volatility = variance.sqrt();
    if !slope.is_finite() || !volatility.is_finite() { return 1; }
    unsafe { output.write(slope); output.add(1).write(volatility); }
    0
}

#[cfg(test)]
mod market_native_tests {
    use super::*;
    #[test]
    fn exact_delta_and_descriptive_trend() {
        assert_eq!(amount_delta(12345, 12000), Ok(-345));
        assert!(amount_delta(-1, 0).is_err());
        let xs = [1.0, 3.0, 5.0];
        let mut out = [0.0; 2];
        assert_eq!(unsafe { uiii_trend_v1(xs.as_ptr(), xs.len(), out.as_mut_ptr()) }, 0);
        assert_eq!(out[0], 2.0);
        assert!((out[1] - (8.0_f64 / 3.0).sqrt()).abs() < 1e-14);
    }
}


/// Relative conversion uplift, preserving the host's zero-control convention.
/// # Safety
/// output must point to a writable f64.
#[no_mangle]
pub unsafe extern "C" fn uiii_uplift_v1(cc: u64, ce: u64, tc: u64, te: u64, output: *mut f64) -> i32 {
    if output.is_null() || cc > ce || tc > te || ce == 0 || te == 0 { return 1; }
    let control = cc as f64 / ce as f64;
    let treatment = tc as f64 / te as f64;
    let result = if control == 0.0 { treatment } else { (treatment - control) / control };
    if !result.is_finite() { return 1; }
    unsafe { output.write(result); }
    0
}
