-- Section facts can be present, absent, or ambiguous.
-- Absent and ambiguous rows use an enumerated reason. Present rows leave
-- absent_reason null. This file does not update or delete ticket, section,
-- or decision rows.

alter table rfp_intake.section_facts
    drop constraint if exists section_facts_status_check;

alter table rfp_intake.section_facts
    add constraint section_facts_status_check check (
        status in ('present', 'absent', 'ambiguous')
    );

alter table rfp_intake.section_facts
    drop constraint if exists section_facts_reason_check;

alter table rfp_intake.section_facts
    add constraint section_facts_reason_check check (
        (
            status = 'present'
            and absent_reason is null
        )
        or (
            status = 'absent'
            and absent_reason in ('not_stated', 'currency_not_stated')
        )
        or (
            status = 'ambiguous'
            and absent_reason in (
                'conflicting_values',
                'unclear_unit_basis',
                'unclear_currency'
            )
        )
    );
