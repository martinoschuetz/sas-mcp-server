/*=============================================================================
 * clean_tags_and_asset_desc.sas
 *-----------------------------------------------------------------------------
 * Production Operator-First UX Enrichment Macros for SAS AIoT Anomaly CAFs:
 *   1. %_clean_tags_desc(_tbl, _sess=myS)
 *        Strips redundant '<PAM_ASSET_ID> | ' prefixes from TAG_ID_DESC and
 *        falls back safely to TAG_COLUMN_NM when TAG_ID_DESC is blank.
 *   2. %_enrich_asset_desc(_tbl, _sess=myS)
 *        Enriches PAM_ASSET_ID_DESC ($160) from QASMartStore.DEVICES.DEVICE_DESC
 *        (case-insensitive match, ignoring '?' placeholders, safe fallback to
 *        existing PAM_ASSET_ID_DESC or PAM_ASSET_ID).
 *   3. %_apply_cas_col_labels(_tbl, _tag_tbl, _sess=myS)
 *        Applies cleaned TAG_ID_DESC as CAS column LABEL= onto numeric sensor
 *        columns of STABLE_PLOT_TABLE and FIL_TRANSPOSE_TABLE so STABLEPERIOD
 *        and Score Data time-series axes show human descriptions instead of
 *        raw SCADA tag codes.
 *
 * All three macros preserve the caller's active `options sessref`, promote
 * updated tables to global scope in QASAnlOut, and persist `.sashdat` backups.
 *============================================================================*/

%macro _clean_tags_desc(_tbl, _sess=myS);
   %local _orig_sess;
   %let _orig_sess = %sysfunc(getoption(sessref));
   libname _qtag cas caslib="QASAnlOut" sessref=&_sess.;
   %if %sysfunc(exist(_qtag.&_tbl.)) %then %do;
      data work._tags_cln;
         set _qtag.&_tbl.;
         length _pfx $128 _dsc $200;
         _dsc = coalescec(strip(TAG_ID_DESC), strip(TAG_COLUMN_NM));
         _pfx = strip(PAM_ASSET_ID) || ' |';
         if lengthn(_dsc) > lengthn(_pfx) and substr(_dsc, 1, lengthn(_pfx)) = _pfx then
            _dsc = strip(substr(_dsc, lengthn(_pfx) + 1));
         TAG_ID_DESC = _dsc;
         drop _pfx _dsc;
      run;
      proc cas;
         session &_sess.;
         table.dropTable / caslib="QASAnlOut" name="&_tbl." quiet=true;
      run;
      quit;
      data _qtag.&_tbl.(promote=yes);
         set work._tags_cln;
      run;
      proc cas;
         session &_sess.;
         table.save / caslib="QASAnlOut" compress=true name="&_tbl..sashdat"
                      replace=true table={caslib="QASAnlOut", name="&_tbl."};
      run;
      quit;
      proc datasets lib=work nolist nodetails; delete _tags_cln; quit;
   %end;
   libname _qtag clear;
   %if %length(&_orig_sess.) > 0 %then %do;
      options sessref=&_orig_sess.;
   %end;
%mend _clean_tags_desc;


%macro _enrich_asset_desc(_tbl, _sess=myS);
   %local _dsid _has_desc _rc _orig_sess;
   %let _orig_sess = %sysfunc(getoption(sessref));
   libname _qanl cas caslib="QASAnlOut" sessref=&_sess.;
   libname _qdev cas caslib="QASMartStore" sessref=&_sess.;
   %if %sysfunc(exist(_qanl.&_tbl.)) %then %do;
      %let _dsid = %sysfunc(open(_qanl.&_tbl.));
      %let _has_desc = 0;
      %if &_dsid. > 0 %then %do;
         %let _has_desc = %sysfunc(varnum(&_dsid., PAM_ASSET_ID_DESC));
         %let _rc = %sysfunc(close(&_dsid.));
      %end;
      %if %sysfunc(exist(_qdev.DEVICES)) %then %do;
         proc sort data=_qdev.DEVICES(keep=DEVICE_ID DEVICE_DESC
               where=(not missing(DEVICE_ID) and strip(DEVICE_ID) ne '?'
                      and not missing(DEVICE_DESC) and strip(DEVICE_DESC) ne '?'))
            out=work._dev_desc_map nodupkey;
            by DEVICE_ID;
         run;
         data work._dev_desc_map;
            set work._dev_desc_map;
            length _DEV_ID_UP $100;
            _DEV_ID_UP = upcase(strip(DEVICE_ID));
         run;
         proc sort data=work._dev_desc_map nodupkey; by _DEV_ID_UP; run;
         proc sql noprint;
            create table work._ast_enr as
            select a.*,
                   %if &_has_desc. > 0 %then %do;
                      coalescec(strip(d.DEVICE_DESC), strip(a.PAM_ASSET_ID_DESC), strip(a.PAM_ASSET_ID))
                   %end;
                   %else %do;
                      coalescec(strip(d.DEVICE_DESC), strip(a.PAM_ASSET_ID))
                   %end;
                   as _PAM_AST_DESC_NEW length=160
            from _qanl.&_tbl. a
            left join work._dev_desc_map d
               on upcase(strip(a.PAM_ASSET_ID)) = d._DEV_ID_UP;
         quit;
      %end;
      %else %do;
         data work._ast_enr;
            set _qanl.&_tbl.;
            length _PAM_AST_DESC_NEW $160;
            %if &_has_desc. > 0 %then %do;
               _PAM_AST_DESC_NEW = coalescec(strip(PAM_ASSET_ID_DESC), strip(PAM_ASSET_ID));
            %end;
            %else %do;
               _PAM_AST_DESC_NEW = strip(PAM_ASSET_ID);
            %end;
         run;
      %end;
      data work._ast_enr_out(drop=_PAM_AST_DESC_NEW);
         length PAM_ASSET_ID_DESC $160;
         set work._ast_enr(%if &_has_desc. > 0 %then drop=PAM_ASSET_ID_DESC;);
         PAM_ASSET_ID_DESC = strip(_PAM_AST_DESC_NEW);
      run;
      proc cas;
         session &_sess.;
         table.dropTable / caslib="QASAnlOut" name="&_tbl." quiet=true;
      run;
      quit;
      data _qanl.&_tbl.(promote=yes);
         set work._ast_enr_out;
      run;
      proc cas;
         session &_sess.;
         table.save / caslib="QASAnlOut" compress=true name="&_tbl..sashdat"
                      replace=true table={caslib="QASAnlOut", name="&_tbl."};
      run;
      quit;
      proc datasets lib=work nolist nodetails; delete _dev_desc_map _ast_enr _ast_enr_out; quit;
   %end;
   libname _qdev clear;
   libname _qanl clear;
   %if %length(&_orig_sess.) > 0 %then %do;
      options sessref=&_orig_sess.;
   %end;
%mend _enrich_asset_desc;


%macro _apply_cas_col_labels(_tbl, _tag_tbl, _sess=myS);
   %local _n_lbl _orig_sess;
   %let _orig_sess = %sysfunc(getoption(sessref));
   libname _qlbl cas caslib="QASAnlOut" sessref=&_sess.;
   %if %sysfunc(exist(_qlbl.&_tbl.)) and %sysfunc(exist(_qlbl.&_tag_tbl.)) %then %do;
      proc sql noprint;
         create table work._col_lbls as
         select distinct upcase(strip(TAG_COLUMN_NM)) as _COL_UP length=64,
                strip(TAG_ID_DESC) as _TAG_LBL length=200
         from _qlbl.&_tag_tbl.
         where not missing(TAG_COLUMN_NM) and not missing(TAG_ID_DESC);
      quit;
      proc sort data=work._col_lbls nodupkey; by _COL_UP; run;

      proc contents data=_qlbl.&_tbl. out=work._tbl_cols(keep=name type) noprint; run;

      proc sql noprint;
         create table work._lbl_alter as
         select t.name as _COL_NM length=64, l._TAG_LBL
         from work._tbl_cols t
         inner join work._col_lbls l
            on upcase(strip(t.name)) = l._COL_UP
         where t.type = 1
           and upcase(strip(t.name)) not in ('DATETIME', 'PAM_ASSET_ID', 'ASSET_ID', '_INDEX_');
         select count(*) into :_n_lbl trimmed from work._lbl_alter;
      quit;

      %if &_n_lbl. > 0 %then %do;
         filename _caslbl temp;
         data _null_;
            set work._lbl_alter end=_eof;
            file _caslbl lrecl=1024;
            length _nm $64 _lb $240 _nml _lbl 8;
            if _n_ = 1 then do;
               put "table.alterTable / caslib='QASAnlOut' name='&_tbl.' columns={";
            end;
            _nm = tranwrd(strip(_COL_NM), "'", "''");
            _lb = tranwrd(strip(_TAG_LBL), "'", "''");
            _nml = lengthn(_nm);
            _lbl = lengthn(_lb);
            if _eof then
               put "  {name='" _nm $varying64. _nml "', label='" _lb $varying240. _lbl "'}";
            else
               put "  {name='" _nm $varying64. _nml "', label='" _lb $varying240. _lbl "'},";
            if _eof then do;
               put "};";
            end;
         run;
         proc cas;
            session &_sess.;
            %include _caslbl;
            table.save / caslib="QASAnlOut" name="&_tbl..sashdat"
                         replace=true table={caslib="QASAnlOut", name="&_tbl."};
         run;
         quit;
         filename _caslbl clear;
      %end;
      proc datasets lib=work nolist nodetails; delete _col_lbls _tbl_cols _lbl_alter; quit;
   %end;
   libname _qlbl clear;
   %if %length(&_orig_sess.) > 0 %then %do;
      options sessref=&_orig_sess.;
   %end;
%mend _apply_cas_col_labels;
