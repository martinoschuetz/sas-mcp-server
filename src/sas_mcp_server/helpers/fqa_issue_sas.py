# Copyright © 2025, SAS Institute Inc., Cary, NC, USA.  All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""SAS programs for FQA issue building, and parsers for what they print.

Three programs, each one compute snippet with its own CAS session:

* :func:`pair_program` — pools the alerts of the given Emerging Issues runs
  (plus the alerts stored in the issue registry), resolves every alert to the
  vehicles it stands for, and computes the unit-level pair statistics.
* :func:`issue_program` — given the alert-to-issue mapping, computes the
  issue-level numbers: vehicles counted once, population at risk, monthly
  failure rate with its trend, a 12-month projection and the issue pairs.
* :func:`save_program` — writes one snapshot to the registry tables.

**How an alert becomes vehicles.** An Emerging Issues alert is one combination
of breakout values (for example model x primary part) over a window of build
months. Its vehicles are the units built in that window that have a claim with
the alert's claim-level codes; its population at risk is every unit built in
that window with the alert's product-level codes. The breakout columns are read
from the alert table itself, so runs with different breakouts can be pooled.
Only the columns in :data:`BREAKOUT_COLUMNS` are understood; a run with another
breakout column is skipped and reported. The run's data-selection filter is not
applied, so the counts can differ from the ``Events_AP`` FQA reports.

All work tables are session tables in ``CASUSER`` and vanish with the session.
Results are printed to the log as ``ISS_<kind>|...`` lines, one row each.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

# breakout column -> where its value lives: "P" on the unit (product), "C" on the claim
BREAKOUT_COLUMNS: dict[str, str] = {
    "MODEL_CD": "P",
    "PRIM_REPL_PART_CD": "C",
    "PRIM_LABOR_CD": "C",
    "CSTMR_COUNTRY_CD": "P",
    "CSTMR_STATE_CD": "P",
}
REGISTRY_ISSUES = "FQAAGENT_ISSUES"
REGISTRY_ALERTS = "FQAAGENT_ISSUE_ALERTS"

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,31}$")
_SUFFIX_RE = re.compile(r"^[A-Za-z0-9_]{1,32}$")
_KEY_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
_ISSUE_RE = re.compile(r"^[A-Za-z0-9_\-]{1,32}$")
_CODE_RE = re.compile(r"^[^|'\"\n\r;&%]{0,100}$")

ALERT_FIELDS = (
    "key", "run_short", "is_new", "known_issue_id", "alert_type", "keyset",
    "MODEL_CD", "PRIM_REPL_PART_CD", "PRIM_LABOR_CD", "CSTMR_COUNTRY_CD", "CSTMR_STATE_CD",
    "start_ym", "end_ym", "issue_date", "score", "cost_score", "events", "events_ap",
    "n_units", "n_claims", "n_comments",
)
PAIR_FIELDS = (
    "a", "b", "n_a", "n_b", "n_shared", "jaccard", "month_sim", "geo_sim",
    "n_a_before_b", "n_b_before_a", "lead_days_sum", "text_sim",
)
ISSUE_FIELDS = (
    "issue_id", "n_units", "n_claims", "n_population", "at_risk_units", "top_market", "top_market_share",
    "first_build_ym", "last_build_ym", "months_since_last_alert", "slope", "p_value", "n_months",
    "rate_last", "claims_12m", "forecast_12m", "history_months",
)
ISSUE_PAIR_FIELDS = (
    "a", "b", "n_a", "n_b", "n_shared", "n_a_before_b", "n_b_before_a", "lead_days_sum", "build_sim",
)
SERIES_FIELDS = ("issue_id", "ym", "claims", "at_risk", "rate")
REGISTRY_FIELDS = ("issue_id", "status", "trend", "snapshot_date")
_NUMERIC = {
    "is_new", "start_ym", "end_ym", "score", "cost_score", "events", "events_ap", "n_units", "n_claims",
    "n_comments", "n_a", "n_b", "n_shared", "jaccard", "month_sim", "geo_sim", "n_a_before_b", "n_b_before_a",
    "lead_days_sum", "text_sim", "n_population", "at_risk_units", "top_market_share", "first_build_ym",
    "last_build_ym", "months_since_last_alert", "slope", "p_value", "n_months", "rate_last", "claims_12m",
    "forecast_12m", "history_months", "build_sim", "ym", "claims", "at_risk", "rate",
}
_KINDS = {
    "ISS_A": ("alerts", ALERT_FIELDS),
    "ISS_P": ("pairs", PAIR_FIELDS),
    "ISS_I": ("issues", ISSUE_FIELDS),
    "ISS_Q": ("issue_pairs", ISSUE_PAIR_FIELDS),
    "ISS_S": ("series", SERIES_FIELDS),
    "ISS_R": ("registry", REGISTRY_FIELDS),
}


class IssueSasError(ValueError):
    """An argument cannot be written into a SAS program safely."""


def _ident(value: str, label: str) -> str:
    if not _IDENT_RE.match(value or ""):
        raise IssueSasError(f"Invalid {label}: {value!r}")
    return value


def _suffix(value: str, label: str) -> str:
    if not _SUFFIX_RE.match(value or ""):
        raise IssueSasError(f"Invalid {label}: {value!r}")
    return value.upper()


def _registry_loader(caslib: str) -> str:
    """Load a registry table from its saved file when it is not in memory (e.g. after a CAS restart).

    Without this a restart would make the registry look empty, and the next save would overwrite it.
    The table is loaded into the session only; nothing is promoted or changed.
    """
    return f"""
proc cas;
  do tbl over {{"{REGISTRY_ISSUES}", "{REGISTRY_ALERTS}"}};
    table.tableExists result=e / caslib="{caslib}" name=tbl;
    if e.exists = 0 then do;
      table.fileInfo result=f / caslib="{caslib}";
      found = "";
      if exists(f, "FileInfo") then do row over f.FileInfo;
        if upcase(row.Name) = upcase(tbl || ".sashdat") then found = row.Name;
      end;
      if found ne "" then table.loadTable / caslib="{caslib}" path=found casout={{caslib="{caslib}", name=tbl}};
    end;
  end;
quit;
"""


# --------------------------------------------------------------------------- shared prelude
def _prelude(runs: Sequence[Mapping[str, Any]], registry_caslib: str | None) -> str:
    """Session, alert pool, claims and units, alert claims and alert units (tables _iss_*)."""
    bcols = " ".join(BREAKOUT_COLUMNS)
    calls = []
    for run in runs:
        short = _suffix(str(run["short_id"]), "short_id")
        table = _ident(str(run["table"]).upper(), "alert table")
        calls.append(f"%_iss_add_run(short={short}, tbl={table}, isnew={1 if run.get('is_new') else 0});")
    registry = ""
    if registry_caslib:
        caslib = _ident(registry_caslib, "registry caslib")
        registry = f"""
libname _reg cas caslib="{caslib}" sessref=_iss;
{_registry_loader(caslib)}
%macro _iss_registry;
  %if %sysfunc(exist(_reg.{REGISTRY_ALERTS})) %then %do;
    data work._iss_r0;
      length alert_key $64 run_short $16 keyset $120 {bcols} $100 alert_type $20 known_issue $32;
      set _reg.{REGISTRY_ALERTS};
      known_issue = ISSUE_ID; is_new = 0;
      keep alert_key run_short keyset {bcols} alert_type known_issue is_new start_ym end_ym issue_dt
           score cost_score events events_ap;
    run;
  %end;
  %if %sysfunc(exist(_reg.{REGISTRY_ISSUES})) %then %do;
    proc sort data=_reg.{REGISTRY_ISSUES} out=work._iss_reg; by ISSUE_ID SNAPSHOT_DATE; run;
    data _null_;
      set work._iss_reg; by ISSUE_ID;
      if last.ISSUE_ID then
        put "ISS_R|" ISSUE_ID +(-1) "|" STATUS +(-1) "|" TREND +(-1) "|" SNAPSHOT_DATE yymmdd10.;
    run;
  %end;
%mend _iss_registry;
%_iss_registry;
"""
    return f"""
options nonotes nosource linesize=max;
cas _iss;
libname _anl cas caslib="QASANLOUT" sessref=_iss;
libname _cu cas caslib="CASUSER" sessref=_iss;
%let _iss_bcols={bcols};
%let _iss_nruns=0;
proc datasets lib=work nolist nowarn; delete _iss_: ; quit;

%macro _iss_add_run(short=, tbl=, isnew=0);
  %local dsid stop keys unknown i nm rc;
  %if not %sysfunc(exist(_anl.&tbl)) %then %do;
    %put ISS_SKIP|&short|alert table &tbl is not loaded in QASANLOUT;
    %return;
  %end;
  %let dsid=%sysfunc(open(_anl.&tbl));
  %let stop=%sysfunc(varnum(&dsid, alert_start_date));
  %let keys=; %let unknown=;
  %do i=1 %to %eval(&stop-1);
    %let nm=%upcase(%sysfunc(varname(&dsid, &i)));
    %if %sysfunc(prxmatch(/_DESC$/, &nm)) %then %do; %end;
    %else %if %sysfunc(indexw(&_iss_bcols, &nm)) %then %let keys=&keys &nm;
    %else %let unknown=&unknown &nm;
  %end;
  %let rc=%sysfunc(close(&dsid));
  %if &stop=0 or %length(&keys)=0 or %length(&unknown)>0 %then %do;
    %put ISS_SKIP|&short|unsupported breakout (understood: &keys / not understood: &unknown);
    %return;
  %end;
  %let _iss_nruns=%eval(&_iss_nruns+1);
  data work._iss_r&_iss_nruns;
    length alert_key $64 run_short $16 keyset $120 &_iss_bcols $100 alert_type $20 known_issue $32
           score cost_score Events Events_AP alert_issue_date 8;
    set _anl.&tbl;
    where upcase(alert_type) = "PRODUCTIONPERIOD";
    run_short = "&short"; keyset = "&keys"; is_new = &isnew; known_issue = "";
    alert_key = strip(comment_id);
    start_ym = year(alert_start_date) * 100 + month(alert_start_date);
    end_ym = year(alert_end_date) * 100 + month(alert_end_date);
    issue_dt = alert_issue_date;
    events_ap = Events_AP;
    keep alert_key run_short keyset &_iss_bcols alert_type known_issue is_new start_ym end_ym issue_dt
         score cost_score events events_ap;
  run;
%mend _iss_add_run;
{registry}
{chr(10).join(calls)}

%macro _iss_pool;
  %global _iss_ok _iss_nks _iss_asof _iss_kslist;
  %let _iss_ok=0; %let _iss_nks=0;
  %if &_iss_nruns=0 and not %sysfunc(exist(work._iss_r0)) %then %return;
  data work._iss_all;
    set %if %sysfunc(exist(work._iss_r0)) %then work._iss_r0;
        %do i=1 %to &_iss_nruns; work._iss_r&i %end; ;
    if missing(alert_key) then delete;
  run;
  proc sort data=work._iss_all nodupkey; by alert_key; run;
  proc sql noprint;
    select count(*) into :_iss_ok trimmed from work._iss_all;
    select max(issue_dt) into :_iss_asof trimmed from work._iss_all;
    select distinct strip(keyset) into :_iss_kslist separated by '#' from work._iss_all;
    %let _iss_nks=&sqlobs;
  quit;
  data _cu._iss_alerts; set work._iss_all; run;
%mend _iss_pool;
%_iss_pool;

%macro _iss_join(ks, level, a=a, u=u);
  /* ON clause: equality on the keyset columns stored at the given level (P unit, C claim, A all) */
  %local j c first;
  %let first=1;
  %do j=1 %to %sysfunc(countw(&ks, %str( )));
    %let c=%scan(&ks, &j, %str( ));
    %if &level=A or (&level=P and %sysfunc(indexw(MODEL_CD CSTMR_COUNTRY_CD CSTMR_STATE_CD, &c))) %then %do;
      %if &first=0 %then and; &a..&c = &u..&c
      %let first=0;
    %end;
  %end;
  %if &first=1 %then 1 = 1;
%mend _iss_join;

%macro _iss_units;
  %if &_iss_ok=0 %then %return;
  proc fedsql sessref=_iss;
    create table casuser."_iss_produ" {{options replace=true}} as
    select p.PRODUCT_ID, year(p.PRODUCTION_DATE) * 100 + month(p.PRODUCTION_DATE) as build_ym,
           m.MODEL_CD, cs.CSTMR_COUNTRY_CD, cs.CSTMR_STATE_CD
    from QASMartStore.PRODUCT p
      left join QASMartStore.MODEL m on p.MODEL_CD_RK = m.MODEL_CD_RK
      left join QASMartStore.CSTMR cs on p.CSTMR_CD_RK = cs.CSTMR_CD_RK;
    create table casuser."_iss_claimu" {{options replace=true}} as
    select c.PRODUCT_ID, c.EVENT_ID, c.REPAIR_OPEN_DATE as rdate, p.build_ym,
           p.MODEL_CD, p.CSTMR_COUNTRY_CD, p.CSTMR_STATE_CD, rp.PRIM_REPL_PART_CD, lc.PRIM_LABOR_CD
    from QASMartStore.CLAIM c
      inner join casuser."_iss_produ" p on c.PRODUCT_ID = p.PRODUCT_ID
      left join QASMartStore.PRIM_RP rp on c.PRIM_REPL_PART_CD_RK = rp.PRIM_REPL_PART_CD_RK
      left join QASMartStore.PRIM_LC lc on c.PRIM_LABOR_CD_RK = lc.PRIM_LABOR_CD_RK;
    create table casuser."_iss_ac" {{options replace=true}} as
    %do k=1 %to &_iss_nks;
      %if &k>1 %then union all;
      select a.alert_key, u.PRODUCT_ID, u.EVENT_ID, u.rdate, u.build_ym, u.MODEL_CD, u.CSTMR_STATE_CD
      from casuser."_iss_alerts" a inner join casuser."_iss_claimu" u
        on %_iss_join(%scan(&_iss_kslist, &k, #), A)
      where a.keyset = %unquote(%str(%')%scan(&_iss_kslist, &k, #)%str(%'))
        and u.build_ym >= a.start_ym and u.build_ym <= a.end_ym
    %end;
    ;
    create table casuser."_iss_au" {{options replace=true}} as
    select alert_key, PRODUCT_ID, min(rdate) as first_d, count(*) as n_claims, min(build_ym) as build_ym,
           min(MODEL_CD) as MODEL_CD, min(CSTMR_STATE_CD) as st
    from casuser."_iss_ac" group by alert_key, PRODUCT_ID;
  quit;
%mend _iss_units;
%_iss_units;
"""


_EPILOGUE = """
%put ISS_DONE|&_iss_ok;
cas _iss terminate;
"""


# --------------------------------------------------------------------------- program 1
def pair_program(
    runs: Sequence[Mapping[str, Any]],
    *,
    registry_caslib: str | None = None,
    pair_floor: float = 0.05,
    max_pairs: int = 20000,
    min_comments: int = 15,
) -> str:
    """Alerts with their vehicle counts, and the pair statistics of alerts that share vehicles.

    ``runs`` are dicts with ``short_id``, ``table`` (the run's alert table in
    ``QASANLOUT``) and ``is_new``. Only pairs with a vehicle Jaccard of at least
    ``pair_floor`` are returned, strongest first, at most ``max_pairs``.
    """
    floor = float(pair_floor)
    if not 0 <= floor <= 1:
        raise IssueSasError("pair_floor must be between 0 and 1")
    limit, need = int(max_pairs), int(min_comments)
    return _prelude(runs, registry_caslib) + f"""
%macro _iss_pairs;
  %if &_iss_ok=0 %then %return;
  proc fedsql sessref=_iss;
    create table casuser."_iss_cm" {{options replace=true}} as
    select distinct c.alert_key, c.EVENT_ID, m.TECH_COMMENT, m.CSTMR_COMMENT
    from casuser."_iss_ac" c inner join QASMartStore.COMMENT m on c.EVENT_ID = m.EVENT_ID;
    create table casuser."_iss_as" {{options replace=true}} as
    select alert_key, count(*) as n_units, sum(n_claims) as n_claims
    from casuser."_iss_au" group by alert_key;
    create table casuser."_iss_cand" {{options replace=true}} as
    select q.a, q.b, x.n_units as n_a, y.n_units as n_b, q.n_shared, q.n_a_before_b, q.n_b_before_a,
           q.lead_days_sum, q.n_shared * 1.0 / (x.n_units + y.n_units - q.n_shared) as jaccard
    from ( select s.alert_key as a, t.alert_key as b, count(*) as n_shared,
                  sum(case when s.first_d < t.first_d then 1 else 0 end) as n_a_before_b,
                  sum(case when t.first_d < s.first_d then 1 else 0 end) as n_b_before_a,
                  sum(abs(t.first_d - s.first_d)) as lead_days_sum
           from casuser."_iss_au" s inner join casuser."_iss_au" t on s.PRODUCT_ID = t.PRODUCT_ID
           where s.alert_key < t.alert_key group by s.alert_key, t.alert_key ) q
      inner join casuser."_iss_as" x on q.a = x.alert_key
      inner join casuser."_iss_as" y on q.b = y.alert_key
    where q.n_shared * 1.0 / (x.n_units + y.n_units - q.n_shared) >= {floor};
    create table casuser."_iss_prof" {{options replace=true}} as
    select u.alert_key, 'M' as dim, cast(u.build_ym as varchar(20)) as lvl, count(*) * 1.0 / s.n_units as share
    from casuser."_iss_au" u inner join casuser."_iss_as" s on u.alert_key = s.alert_key
    group by u.alert_key, u.build_ym, s.n_units
    union all
    select u.alert_key, 'G' as dim, cast(u.st as varchar(20)) as lvl, count(*) * 1.0 / s.n_units as share
    from casuser."_iss_au" u inner join casuser."_iss_as" s on u.alert_key = s.alert_key
    group by u.alert_key, u.st, s.n_units;
    create table casuser."_iss_sim" {{options replace=true}} as
    select c.a, c.b,
           sum(case when x.dim = 'M' then (case when x.share < y.share then x.share else y.share end) else 0 end)
             as month_sim,
           sum(case when x.dim = 'G' then (case when x.share < y.share then x.share else y.share end) else 0 end)
             as geo_sim
    from casuser."_iss_cand" c
      inner join casuser."_iss_prof" x on x.alert_key = c.a
      inner join casuser."_iss_prof" y on y.alert_key = c.b and y.dim = x.dim and y.lvl = x.lvl
    group by c.a, c.b;
  quit;

  /* technician and customer comment terms per alert (small: comments are sparse) */
  data work._iss_terms(keep=alert_key term) work._iss_ncm(keep=alert_key EVENT_ID);
    set _cu._iss_cm;
    length txt $420 term $40;
    txt = lowcase(catx(' ', ifc(TECH_COMMENT = '?', '', TECH_COMMENT), ifc(CSTMR_COMMENT = '?', '', CSTMR_COMMENT)));
    if missing(txt) then delete;
    output work._iss_ncm;
    do i = 1 to countw(txt, ' .,;:!?()/"-');
      term = scan(txt, i, ' .,;:!?()/"-');
      if length(term) >= 4 and not anydigit(term) then output work._iss_terms;
    end;
  run;
  proc sort data=work._iss_terms nodupkey; by alert_key term; run;
  proc sql;
    create table work._iss_nc as select alert_key, count(distinct EVENT_ID) as n_comments
      from work._iss_ncm group by alert_key;
    /* drop terms that occur for more than half of the alerts with comments: they do not discriminate */
    create table work._iss_t2 as select t.* from work._iss_terms t
      where t.alert_key in (select alert_key from work._iss_nc where n_comments >= {need})
      group by t.term having count(*) <= 0.5 * (select count(*) from work._iss_nc where n_comments >= {need})
                             or (select count(*) from work._iss_nc where n_comments >= {need}) <= 2;
    create table work._iss_nt as select alert_key, count(*) as n_terms from work._iss_t2 group by alert_key;
    create table work._iss_cand as select * from _cu._iss_cand;
    create table work._iss_ts as
      select c.a, c.b, count(*) as n_common
      from work._iss_cand c, work._iss_t2 x, work._iss_t2 y
      where x.alert_key = c.a and y.alert_key = c.b and x.term = y.term group by c.a, c.b;
    create table work._iss_out_p as
      select c.*, s.month_sim, s.geo_sim,
             case when na.n_terms > 0 and nb.n_terms > 0
                  then coalesce(ts.n_common, 0) / (na.n_terms + nb.n_terms - coalesce(ts.n_common, 0)) end as text_sim
      from work._iss_cand c
        left join _cu._iss_sim s on c.a = s.a and c.b = s.b
        left join work._iss_ts ts on c.a = ts.a and c.b = ts.b
        left join work._iss_nt na on c.a = na.alert_key
        left join work._iss_nt nb on c.b = nb.alert_key
      order by jaccard desc, a, b;
    create table work._iss_out_a as
      select a.*, coalesce(s.n_units, 0) as n_units, coalesce(s.n_claims, 0) as n_claims,
             coalesce(n.n_comments, 0) as n_comments
      from work._iss_all a
        left join _cu._iss_as s on a.alert_key = s.alert_key
        left join work._iss_nc n on a.alert_key = n.alert_key
      order by alert_key;
    select count(*) into :_iss_np trimmed from work._iss_out_p;
  quit;
  %put ISS_META|alerts=&_iss_ok|pairs=&_iss_np|pairs_returned=%sysfunc(min(&_iss_np, {limit}))|asof=&_iss_asof;
  data _null_;
    set work._iss_out_a;
    put "ISS_A|" alert_key +(-1) "|" run_short +(-1) "|" is_new +(-1) "|" known_issue +(-1) "|" alert_type +(-1)
        "|" keyset +(-1) "|" MODEL_CD +(-1) "|" PRIM_REPL_PART_CD +(-1) "|" PRIM_LABOR_CD +(-1)
        "|" CSTMR_COUNTRY_CD +(-1) "|" CSTMR_STATE_CD +(-1) "|" start_ym +(-1) "|" end_ym +(-1)
        "|" issue_dt yymmdd10. "|" score best12. "|" cost_score best12. "|" events best12. "|" events_ap best12.
        "|" n_units best12. "|" n_claims best12. "|" n_comments best12.;
  run;
  data _null_;
    set work._iss_out_p(obs={limit});
    put "ISS_P|" a +(-1) "|" b +(-1) "|" n_a best12. "|" n_b best12. "|" n_shared best12. "|" jaccard 8.6
        "|" month_sim 8.6 "|" geo_sim 8.6 "|" n_a_before_b best12. "|" n_b_before_a best12.
        "|" lead_days_sum best12. "|" text_sim 8.6;
  run;
%mend _iss_pairs;
%_iss_pairs;
""" + _EPILOGUE


# --------------------------------------------------------------------------- program 2
def issue_program(
    runs: Sequence[Mapping[str, Any]],
    mapping: Iterable[tuple[str, str]],
    *,
    registry_caslib: str | None = None,
    lag_months: int = 1,
    trend_months: int = 12,
    forecast_min_months: int = 24,
    series_months: int = 24,
    relation_build_floor: float = 0.8,
) -> str:
    """Issue-level numbers for a given alert-to-issue mapping (pairs of alert key, issue id)."""
    rows = []
    for key, issue_id in mapping:
        if not _KEY_RE.match(str(key)) or not _ISSUE_RE.match(str(issue_id)):
            raise IssueSasError(f"Invalid alert key or issue id: {key!r} / {issue_id!r}")
        rows.append(f"{key}|{issue_id}")
    if not rows:
        raise IssueSasError("The alert-to-issue mapping is empty")
    lag, trend, fmin, smon = int(lag_months), int(trend_months), int(forecast_min_months), int(series_months)
    bfloor = float(relation_build_floor)
    datalines = "\n".join(rows)
    return _prelude(runs, registry_caslib) + f"""
data work._iss_map;
  infile datalines dlm='|' truncover;
  length alert_key $64 issue_id $32;
  input alert_key $ issue_id $;
datalines;
{datalines}
;
run;

%macro _iss_issues;
  %if &_iss_ok=0 %then %return;
  data _cu._iss_map; set work._iss_map; run;
  proc fedsql sessref=_iss;
    create table casuser."_iss_iu" {{options replace=true}} as
    select m.issue_id, u.PRODUCT_ID, min(u.first_d) as first_d, min(u.build_ym) as build_ym,
           min(u.MODEL_CD) as MODEL_CD, min(u.st) as st
    from casuser."_iss_au" u inner join casuser."_iss_map" m on u.alert_key = m.alert_key
    group by m.issue_id, u.PRODUCT_ID;
    create table casuser."_iss_ie" {{options replace=true}} as
    select distinct m.issue_id, c.EVENT_ID, year(c.rdate) * 100 + month(c.rdate) as ym
    from casuser."_iss_ac" c inner join casuser."_iss_map" m on c.alert_key = m.alert_key;
    create table casuser."_iss_icm" {{options replace=true}} as
    select issue_id, ym, count(*) as claims from casuser."_iss_ie" group by issue_id, ym;
    create table casuser."_iss_pop" {{options replace=true}} as
    %do k=1 %to &_iss_nks;
      %if &k>1 %then union;
      select distinct m.issue_id, p.PRODUCT_ID, p.build_ym
      from casuser."_iss_alerts" a
        inner join casuser."_iss_map" m on a.alert_key = m.alert_key
        inner join casuser."_iss_produ" p
          on %_iss_join(%scan(&_iss_kslist, &k, #), P, u=p)
             and p.build_ym >= a.start_ym and p.build_ym <= a.end_ym
      where a.keyset = %unquote(%str(%')%scan(&_iss_kslist, &k, #)%str(%'))
    %end;
    ;
    create table casuser."_iss_popm" {{options replace=true}} as
    select issue_id, build_ym, count(*) as n_built from casuser."_iss_pop" group by issue_id, build_ym;
    create table casuser."_iss_is" {{options replace=true}} as
    select u.issue_id, u.n_units, e.n_claims, p.n_population, w.first_build_ym, w.last_build_ym
    from ( select issue_id, count(*) as n_units from casuser."_iss_iu" group by issue_id ) u
      left join ( select issue_id, count(*) as n_claims from casuser."_iss_ie" group by issue_id ) e
        on u.issue_id = e.issue_id
      left join ( select issue_id, count(*) as n_population from casuser."_iss_pop" group by issue_id ) p
        on u.issue_id = p.issue_id
      left join ( select m.issue_id, min(a.start_ym) as first_build_ym, max(a.end_ym) as last_build_ym
                  from casuser."_iss_alerts" a inner join casuser."_iss_map" m on a.alert_key = m.alert_key
                  group by m.issue_id ) w on u.issue_id = w.issue_id;
    create table casuser."_iss_geo" {{options replace=true}} as
    select issue_id, st, count(*) as n from casuser."_iss_iu" group by issue_id, st;
    create table casuser."_iss_ipr" {{options replace=true}} as
    select u.issue_id, cast(u.MODEL_CD as varchar(100)) || '|' || cast(u.build_ym as varchar(20)) as lvl,
           count(*) * 1.0 / s.n_units as share
    from casuser."_iss_iu" u inner join casuser."_iss_is" s on u.issue_id = s.issue_id
    group by u.issue_id, u.MODEL_CD, u.build_ym, s.n_units;
    create table casuser."_iss_iq" {{options replace=true}} as
    select s.issue_id as a, t.issue_id as b, count(*) as n_shared,
           sum(case when s.first_d < t.first_d then 1 else 0 end) as n_a_before_b,
           sum(case when t.first_d < s.first_d then 1 else 0 end) as n_b_before_a,
           sum(abs(t.first_d - s.first_d)) as lead_days_sum
    from casuser."_iss_iu" s inner join casuser."_iss_iu" t on s.PRODUCT_ID = t.PRODUCT_ID
    where s.issue_id < t.issue_id group by s.issue_id, t.issue_id;
    create table casuser."_iss_ib" {{options replace=true}} as
    select x.issue_id as a, y.issue_id as b,
           sum(case when x.share < y.share then x.share else y.share end) as build_sim
    from casuser."_iss_ipr" x inner join casuser."_iss_ipr" y on x.lvl = y.lvl
    where x.issue_id < y.issue_id group by x.issue_id, y.issue_id;
  quit;

  /* monthly series per issue: failures and population at risk (built up to that month) */
  %let _iss_end=%sysfunc(intnx(month, &_iss_asof, -{lag}, b));
  proc sql;
    create table work._iss_is as select * from _cu._iss_is order by issue_id;
    create table work._iss_icm as select * from _cu._iss_icm;
    create table work._iss_popm as select * from _cu._iss_popm;
    create table work._iss_first as select issue_id, min(ym) as first_ym from work._iss_icm group by issue_id;
  quit;
  data work._iss_grid;
    set work._iss_first;
    month = mdy(mod(first_ym, 100), 1, int(first_ym / 100));
    do while (month <= &_iss_end);
      ym = year(month) * 100 + month(month);
      output;
      month = intnx('month', month, 1, 'b');
    end;
    format month yymmd7.;
    keep issue_id month ym;
  run;
  proc sql;
    create table work._iss_series as
    select g.issue_id, g.month, g.ym, coalesce(c.claims, 0) as claims,
           (select sum(p.n_built) from work._iss_popm p where p.issue_id = g.issue_id and p.build_ym <= g.ym)
             as at_risk
    from work._iss_grid g left join work._iss_icm c on g.issue_id = c.issue_id and g.ym = c.ym
    order by g.issue_id, g.month;
  quit;
  data work._iss_series;
    set work._iss_series; by issue_id;
    if at_risk > 0 then rate = claims / at_risk * 1000;
    if first.issue_id then hist = 0;
    hist + 1;
  run;
  proc sql;
    create table work._iss_hist as select issue_id, max(hist) as history_months, max(month) as last_month
      from work._iss_series group by issue_id order by issue_id;
    create table work._iss_tr as
      select s.issue_id, s.month, s.rate, s.claims, s.hist - (h.history_months - {trend}) as t
      from work._iss_series s inner join work._iss_hist h on s.issue_id = h.issue_id
      where s.hist > h.history_months - {trend} and s.rate is not null
      order by s.issue_id, s.month;
    create table work._iss_trn as
      select issue_id, count(*) as n_months, sum(claims) as claims_12m from work._iss_tr group by issue_id;
    create table work._iss_last as
      select s.issue_id, s.rate as rate_last from work._iss_series s inner join work._iss_hist h
      on s.issue_id = h.issue_id and s.month = h.last_month;
  quit;
  data work._iss_pe; length issue_id $32 Variable $32; Estimate = .; Probt = .; stop; run;
  ods exclude all;
  ods output ParameterEstimates=work._iss_pe;
  proc reg data=work._iss_tr(where=(t is not missing));
    by issue_id; model rate = t;
  run; quit;
  ods output clear;
  /* 12-month projection of the failure count, only with enough history */
  data work._iss_fcin;
    merge work._iss_series work._iss_hist; by issue_id;
    if history_months >= {fmin};
  run;
  data work._iss_fc; length issue_id $32; month = .; PREDICT = .; ACTUAL = .; stop; run;
  %local nfc;
  proc sql noprint; select count(*) into :nfc trimmed from work._iss_fcin; quit;
  %if &nfc>0 %then %do;
    proc esm data=work._iss_fcin outfor=work._iss_fc lead=12 print=none;
      by issue_id; id month interval=month; forecast claims / model=damptrend;
    run;
  %end;
  ods exclude none;
  proc sql;
    create table work._iss_fcs as
      select f.issue_id, sum(max(f.PREDICT, 0)) as forecast_12m
      from work._iss_fc f inner join work._iss_hist h on f.issue_id = h.issue_id
      where f.month > h.last_month group by f.issue_id;
    create table work._iss_geo as select * from _cu._iss_geo order by issue_id, n desc, st;
  quit;
  data work._iss_topgeo;
    set work._iss_geo; by issue_id;
    if first.issue_id;
    rename st = top_market n = top_n;
  run;
  proc sql;
    create table work._iss_out_i as
    select s.issue_id, s.n_units, s.n_claims, s.n_population,
           case when s.n_population is not null then max(s.n_population - s.n_units, 0) end as at_risk_units,
           g.top_market, g.top_n / s.n_units as top_market_share, s.first_build_ym, s.last_build_ym,
           intck('month', mdy(mod(s.last_build_ym, 100), 1, int(s.last_build_ym / 100)), &_iss_asof)
             as months_since_last_alert,
           pe.Estimate as slope, pe.Probt as p_value, coalesce(n.n_months, 0) as n_months, l.rate_last,
           n.claims_12m, f.forecast_12m, h.history_months
    from work._iss_is s
      left join work._iss_topgeo g on s.issue_id = g.issue_id
      left join work._iss_pe(where=(upcase(Variable) = 'T')) pe on s.issue_id = pe.issue_id
      left join work._iss_trn n on s.issue_id = n.issue_id
      left join work._iss_last l on s.issue_id = l.issue_id
      left join work._iss_fcs f on s.issue_id = f.issue_id
      left join work._iss_hist h on s.issue_id = h.issue_id
    order by s.issue_id;
    create table work._iss_out_q as
    select coalesce(q.a, b.a) as a length=32, coalesce(q.b, b.b) as b length=32, x.n_units as n_a,
           y.n_units as n_b, coalesce(q.n_shared, 0) as n_shared, q.n_a_before_b, q.n_b_before_a,
           q.lead_days_sum, b.build_sim
    from _cu._iss_iq q full join _cu._iss_ib b on q.a = b.a and q.b = b.b
      inner join work._iss_is x on coalesce(q.a, b.a) = x.issue_id
      inner join work._iss_is y on coalesce(q.b, b.b) = y.issue_id
    where coalesce(q.n_shared, 0) > 0 or b.build_sim >= {bfloor}
    order by 1, 2;
  quit;
  %put ISS_META|asof=&_iss_asof|series_end=&_iss_end;
  data _null_;
    set work._iss_out_i;
    put "ISS_I|" issue_id +(-1) "|" n_units best12. "|" n_claims best12. "|" n_population best12.
        "|" at_risk_units best12. "|" top_market +(-1) "|" top_market_share 8.6 "|" first_build_ym best12.
        "|" last_build_ym best12. "|" months_since_last_alert best12. "|" slope best12. "|" p_value best12.
        "|" n_months best12. "|" rate_last best12. "|" claims_12m best12. "|" forecast_12m best12.
        "|" history_months best12.;
  run;
  data _null_;
    set work._iss_out_q;
    put "ISS_Q|" a +(-1) "|" b +(-1) "|" n_a best12. "|" n_b best12. "|" n_shared best12.
        "|" n_a_before_b best12. "|" n_b_before_a best12. "|" lead_days_sum best12. "|" build_sim 8.6;
  run;
  data _null_;
    merge work._iss_series work._iss_hist; by issue_id;
    if hist > history_months - {smon};
    put "ISS_S|" issue_id +(-1) "|" ym best12. "|" claims best12. "|" at_risk best12. "|" rate best12.;
  run;
%mend _iss_issues;
%_iss_issues;
""" + _EPILOGUE


# --------------------------------------------------------------------------- program 3
def save_program(
    registry_caslib: str,
    issue_rows: Sequence[Mapping[str, Any]],
    alert_rows: Sequence[Mapping[str, Any]],
    snapshot_date: str,
) -> str:
    """Write one snapshot: append the issue rows, replace the alert membership, save both tables.

    ``issue_rows`` carry ``issue_id``, ``status``, ``trend``, ``priority``,
    ``n_alerts``, ``n_units``; ``alert_rows`` carry ``issue_id`` and the alert
    fields of :data:`ALERT_FIELDS`. An alert already stored under another issue
    moves to the issue of this snapshot.
    """
    caslib = _ident(registry_caslib, "registry caslib")
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", snapshot_date or ""):
        raise IssueSasError(f"Invalid snapshot date: {snapshot_date!r}")

    def text(value: Any, pattern: re.Pattern[str], label: str) -> str:
        cleaned = "" if value is None else str(value).strip()
        if not pattern.match(cleaned):
            raise IssueSasError(f"Invalid {label}: {value!r}")
        return cleaned

    def number(value: Any) -> str:
        if value is None or value == "":
            return "."
        return repr(float(value))

    issue_lines = [
        "|".join([
            text(r["issue_id"], _ISSUE_RE, "issue id"), text(r.get("status") or "OPEN", _ISSUE_RE, "status"),
            text(r.get("trend") or "", _CODE_RE, "trend"), text(r.get("priority") or "", _CODE_RE, "priority"),
            number(r.get("n_alerts")), number(r.get("n_units")),
        ])
        for r in issue_rows
    ]
    alert_lines = [
        "|".join(
            [text(r["issue_id"], _ISSUE_RE, "issue id"), text(r["key"], _KEY_RE, "alert key"),
             text(r.get("run_short") or "", _CODE_RE, "run"), text(r.get("keyset") or "", _CODE_RE, "keyset"),
             text(r.get("alert_type") or "", _CODE_RE, "alert type")]
            + [text(r.get(col) or "", _CODE_RE, col) for col in BREAKOUT_COLUMNS]
            + [number(r.get("start_ym")), number(r.get("end_ym")),
               text(r.get("issue_date") or "", re.compile(r"^(\d{4}-\d{2}-\d{2})?$"), "issue date"),
               number(r.get("score")), number(r.get("cost_score")), number(r.get("events")),
               number(r.get("events_ap"))]
        )
        for r in alert_rows
    ]
    if not issue_lines or not alert_lines:
        raise IssueSasError("Nothing to save: no issues or no alerts")
    bcols = " ".join(BREAKOUT_COLUMNS)
    nl = "\n"
    return f"""
options nonotes nosource linesize=max;
cas _iss;
libname _reg cas caslib="{caslib}" sessref=_iss;
{_registry_loader(caslib)}
data work._iss_new_i;
  infile datalines dlm='|' dsd truncover;
  length ISSUE_ID $32 STATUS $32 TREND $32 PRIORITY $16 N_ALERTS N_UNITS 8;
  input ISSUE_ID $ STATUS $ TREND $ PRIORITY $ N_ALERTS N_UNITS;
  SNAPSHOT_DATE = input("{snapshot_date}", yymmdd10.);
  format SNAPSHOT_DATE yymmdd10.;
datalines;
{nl.join(issue_lines)}
;
run;
data work._iss_new_a;
  infile datalines dlm='|' dsd truncover;
  length ISSUE_ID $32 alert_key $64 run_short $16 keyset $120 alert_type $20 {bcols} $100
         start_ym end_ym 8 _d $10 score cost_score events events_ap 8;
  input ISSUE_ID $ alert_key $ run_short $ keyset $ alert_type $ {' '.join(c + ' $' for c in BREAKOUT_COLUMNS)}
        start_ym end_ym _d $ score cost_score events events_ap;
  issue_dt = input(_d, ?? yymmdd10.);
  SNAPSHOT_DATE = input("{snapshot_date}", yymmdd10.);
  format issue_dt SNAPSHOT_DATE yymmdd10.;
  drop _d;
datalines;
{nl.join(alert_lines)}
;
run;
%macro _iss_save;
  %local had_i had_a;
  %let had_i=%sysfunc(exist(_reg.{REGISTRY_ISSUES}));
  %let had_a=%sysfunc(exist(_reg.{REGISTRY_ALERTS}));
  data work._iss_all_i;
    set %if &had_i %then _reg.{REGISTRY_ISSUES}(where=(SNAPSHOT_DATE ne input("{snapshot_date}", yymmdd10.)));
        work._iss_new_i;
  run;
  proc sort data=work._iss_new_a; by alert_key; run;
  %if &had_a %then %do;
    proc sort data=_reg.{REGISTRY_ALERTS} out=work._iss_old_a; by alert_key; run;
  %end;
  data work._iss_all_a;
    merge %if &had_a %then work._iss_old_a; work._iss_new_a;
    by alert_key;
  run;
  proc casutil incaslib="{caslib}" outcaslib="{caslib}";
    %if &had_i %then %do; droptable casdata="{REGISTRY_ISSUES}" quiet; %end;
    %if &had_a %then %do; droptable casdata="{REGISTRY_ALERTS}" quiet; %end;
    load data=work._iss_all_i casout="{REGISTRY_ISSUES}" promote;
    load data=work._iss_all_a casout="{REGISTRY_ALERTS}" promote;
    save casdata="{REGISTRY_ISSUES}" casout="{REGISTRY_ISSUES}" replace;
    save casdata="{REGISTRY_ALERTS}" casout="{REGISTRY_ALERTS}" replace;
  quit;
  proc sql noprint;
    select count(*) into :ni trimmed from work._iss_all_i;
    select count(*) into :na trimmed from work._iss_all_a;
  quit;
  %put ISS_SAVED|issues_rows=&ni|alert_rows=&na|caslib={caslib};
%mend _iss_save;
%_iss_save;
cas _iss terminate;
"""


# --------------------------------------------------------------------------- parsing
def parse_log(log: str) -> dict[str, Any]:
    """Collect the ``ISS_*`` lines of a program's log into lists of dicts.

    Returns ``alerts``, ``pairs``, ``issues``, ``issue_pairs``, ``series`` and
    ``registry`` rows, the ``meta`` key=value pairs, the ``skipped`` runs, the
    ``saved`` counts, ``done`` (the program reached its end) and the SAS
    ``errors``.
    """
    out: dict[str, Any] = {name: [] for name, _fields in _KINDS.values()}
    out.update({"meta": {}, "skipped": [], "saved": {}, "done": False, "errors": []})
    for raw in (log or "").splitlines():
        line = raw.strip()
        if line.startswith("ERROR"):
            out["errors"].append(line[:300])
            continue
        if not line.startswith("ISS_"):
            continue
        kind, _, rest = line.partition("|")
        parts = [p.strip() for p in rest.split("|")]
        if kind in _KINDS:
            name, fields = _KINDS[kind]
            if len(parts) != len(fields):
                out["errors"].append(f"Malformed {kind} row with {len(parts)} fields: {line[:120]}")
                continue
            row: dict[str, Any] = {}
            for field, value in zip(fields, parts, strict=True):
                if field in _NUMERIC:
                    row[field] = None if value in ("", ".") else float(value)
                else:
                    row[field] = None if value in ("", ".") else value
            out[name].append(row)
        elif kind in ("ISS_META", "ISS_SAVED"):
            target = out["meta"] if kind == "ISS_META" else out["saved"]
            for part in parts:
                name, _, value = part.partition("=")
                target[name] = value
        elif kind == "ISS_SKIP" and len(parts) >= 2:
            out["skipped"].append({"run_short": parts[0], "reason": "|".join(parts[1:])})
        elif kind == "ISS_DONE":
            out["done"] = True
    return out
