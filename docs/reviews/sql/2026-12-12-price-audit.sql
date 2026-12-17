-- Helios price audit, PostgreSQL 16. Run in a fresh psql session on a restored copy.
-- psql -X -v ON_ERROR_STOP=1 -f docs/reviews/sql/2026-12-12-price-audit.sql
-- The transaction is read only. All monetary results use minor currency units.
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '120s';
SET LOCAL lock_timeout = '2s';
SET LOCAL TIME ZONE 'UTC';

-- Check that all projections used by this report describe one Gold rebuild.
SELECT 'current_menu' AS projection, count(*) AS rows,
       min(effective_instant) AS earliest, max(effective_instant) AS latest,
       min(refreshed_at) AS first_refresh, max(refreshed_at) AS last_refresh
FROM gold.current_menu
UNION ALL
SELECT 'price_index', count(*), min(effective_instant), max(effective_instant),
       min(refreshed_at), max(refreshed_at) FROM gold.price_index
UNION ALL
SELECT 'placement', count(*), min(effective_instant), max(effective_instant),
       min(refreshed_at), max(refreshed_at) FROM gold.price_index_placement;

-- Categories carry a mapping version and refresh timestamp, no effective instant.
SELECT mapping_version, count(*) AS assignments, count(DISTINCT venue_id) AS venues,
       min(refreshed_at) AS first_refresh, max(refreshed_at) AS last_refresh
FROM gold.venue_category GROUP BY mapping_version ORDER BY mapping_version;

-- Mirror the current-venue and sole-organization rules in apps/api/routes/venues.py
-- at query time. Compare with a cursor walk of /v1/venues?has_menu=true.
WITH current_venues AS (
    SELECT e.subject_id, e.organization_subject_id,
           count(*) OVER (PARTITION BY e.organization_subject_id) AS branches
    FROM identity.establishment e
    JOIN identity.subject_currentness se ON se.subject_id = e.subject_id AND se.is_current
    JOIN identity.subject_currentness so ON so.subject_id = e.organization_subject_id AND so.is_current
    JOIN identity.subject_currentness sp ON sp.subject_id = e.place_subject_id AND sp.is_current
    WHERE e.operating_status <> 'closed' AND (e.valid_to IS NULL OR e.valid_to > now())
), served AS (
    SELECT DISTINCT subject_id, subject_kind
    FROM gold.current_menu WHERE price_state IN ('priced', 'unknown', 'unavailable')
), covered AS (
    SELECT v.subject_id,
           (s.subject_id IS NOT NULL OR o.subject_id IS NOT NULL) AS has_menu
    FROM current_venues v
    LEFT JOIN served s ON s.subject_id = v.subject_id AND s.subject_kind = 'establishment'
    LEFT JOIN served o ON o.subject_id = v.organization_subject_id
                      AND o.subject_kind = 'organization' AND v.branches = 1
), priced AS (
    SELECT DISTINCT p.venue_id FROM gold.price_index_placement p
    JOIN gold.current_menu g USING (subject_id, subject_kind, source_record_id)
    WHERE g.target_kind IN ('item', 'variant') AND g.price_state = 'priced'
)
SELECT count(c.subject_id) AS current_venues, count(*) FILTER (WHERE c.has_menu) AS with_menu,
       count(p.venue_id) AS with_indexed_price,
       count(*) FILTER (WHERE c.has_menu AND p.venue_id IS NULL) AS menu_only,
       count(*) FILTER (WHERE p.venue_id IS NOT NULL AND c.has_menu IS NOT TRUE) AS check_visibility
FROM covered c FULL JOIN priced p ON p.venue_id = c.subject_id;

-- For each currency compare each grid's sums to the corresponding city row.
SELECT currency_code, category_kind, category_key, area_kind, count(*) AS areas,
       count(*) FILTER (WHERE low_sample) AS thin_areas,
       sum(venue_count) AS venues,
       coalesce(sum(venue_count) FILTER (WHERE low_sample), 0) AS thin_venues,
       sum(priced_count) AS priced_rows, sum(unpriced_count) AS unpriced_rows,
       count(*) FILTER (WHERE low_sample IS DISTINCT FROM (venue_count < min_venues)) AS flag_errors
FROM gold.price_index
GROUP BY currency_code, category_kind, category_key, area_kind ORDER BY 1, 2, 3, 4;

-- Retain rows with no course assertion separately from a missing labeller.
SELECT currency_code, channel, target_kind, price_state, count(*) AS rows,
       count(*) FILTER (WHERE course_labeller IS NULL) AS without_labeller,
       count(*) FILTER (WHERE course IS NULL AND course_labeller IS NOT NULL) AS abstained,
       count(*) FILTER (WHERE price_observed_at < effective_instant - interval '45 days') AS old_rows
FROM gold.current_menu GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4;

-- Compare named sections behind current prices against config/course_pin.json at 4662cdf.
-- Update the pin for later releases. This subset does not replace the labeller's dry run,
-- which also covers pages and sections without any projected prices.
WITH projected AS (
    SELECT g.course, g.course_labeller, g.price_page_id,
           g.target_path::jsonb #>> '{0,1}' AS section_key
    FROM gold.current_menu g
    WHERE g.price_state = 'priced' AND g.target_path::jsonb #>> '{0,0}' = 'section'
)
SELECT count(DISTINCT s.id) AS named_sections,
       count(DISTINCT s.id) FILTER (WHERE l.id IS NULL) AS missing_pin,
       count(*) FILTER (WHERE l.id IS NULL) AS prices_missing_pin,
       count(*) FILTER (WHERE (p.course, p.course_labeller)
                              IS DISTINCT FROM (l.course, l.labeller_version)) AS projection_errors
FROM projected p JOIN menu.menu_section s
    ON s.page_id = p.price_page_id AND s.source_native_key = p.section_key
LEFT JOIN menu.section_course l
    ON l.section_id = s.id AND l.labeller_version = 'course-lexicon-v1@63ed037341a4'
WHERE s.support_kind = 'direct' AND s.effect = 'replace' AND s.name IS NOT NULL;

-- Recompute the city measure with one vote per price span per record, then per venue.
-- Price age uses Gold's observation timestamp. A successful unchanged recheck can be newer.
WITH spans AS (
    SELECT p.venue_id, g.currency_code, g.source_record_id, g.price_evidence_ids,
           min(g.amount_minor) AS amount, count(*) AS priced_rows,
           count(DISTINCT g.amount_minor) AS amounts,
           bool_or(g.price_observed_at < g.effective_instant - interval '45 days') AS some_old,
           bool_and(g.price_observed_at < g.effective_instant - interval '45 days') AS all_old
    FROM gold.current_menu g
    JOIN gold.price_index_placement p USING (subject_id, subject_kind, source_record_id)
    WHERE g.target_kind IN ('item', 'variant') AND g.price_state = 'priced'
    GROUP BY 1, 2, 3, 4
), venues AS (
    SELECT currency_code, venue_id, sum(priced_rows) AS rows,
           percentile_disc(0.5) WITHIN GROUP (ORDER BY amount) AS typical,
           count(*) FILTER (WHERE amounts <> 1) AS conflicting_spans,
           bool_or(some_old) AS some_old, bool_and(all_old) AS all_old
    FROM spans GROUP BY 1, 2
), recomputed AS (
    SELECT currency_code, count(*) AS venues, sum(rows) AS priced,
           sum(conflicting_spans) AS conflicting_spans,
           count(*) FILTER (WHERE some_old) AS some_old, count(*) FILTER (WHERE all_old) AS all_old,
           percentile_disc(0.5) WITHIN GROUP (ORDER BY typical) AS median,
           min(typical) AS lowest, max(typical) AS highest
    FROM venues GROUP BY 1
), stored AS (
    SELECT * FROM gold.price_index WHERE area_kind = 'all' AND category_kind = 'all'
)
SELECT currency_code, r.venues, r.priced, r.conflicting_spans, r.some_old, r.all_old,
       r.median, r.lowest, r.highest, s.venue_count AS stored_venues, s.priced_count AS stored_priced,
       s.median_minor AS stored_median,
       (r.venues, r.priced, r.median, r.lowest, r.highest)
           IS DISTINCT FROM (s.venue_count, s.priced_count, s.median_minor, s.min_minor, s.max_minor)
           AS check_city
FROM recomputed r FULL JOIN stored s USING (currency_code);

-- Review the upper tail with source evidence. High amounts can be entirely valid.
SELECT p.venue_id, g.source_record_id, g.price_page_id, g.currency_code, g.amount_minor,
       g.price_evidence_ids, g.price_confidence, g.price_observed_at
FROM gold.current_menu g
JOIN gold.price_index_placement p USING (subject_id, subject_kind, source_record_id)
WHERE g.target_kind IN ('item', 'variant') AND g.price_state = 'priced'
ORDER BY g.amount_minor DESC, g.id LIMIT 20;

-- Example product checks on the placed USD rows. Counts are listings, not deals or meals.
WITH budget AS (
    SELECT p.venue_id, g.course,
           g.price_observed_at BETWEEN g.effective_instant - interval '45 days'
                                   AND g.effective_instant AS recent
    FROM gold.current_menu g
    JOIN gold.price_index_placement p USING (subject_id, subject_kind, source_record_id)
    WHERE g.target_kind IN ('item', 'variant') AND g.price_state = 'priced'
      AND g.currency_code = 'USD' AND g.amount_minor <= 1000
)
SELECT CASE WHEN grouping(course) = 1 THEN 'all' ELSE coalesce(course, 'no label') END AS cohort,
       count(*) AS listings, count(DISTINCT venue_id) AS venues,
       count(*) FILTER (WHERE recent) AS recent_listings,
       count(DISTINCT venue_id) FILTER (WHERE recent) AS recent_venues
FROM budget GROUP BY GROUPING SETS ((course), ()) ORDER BY cohort;

-- Fixed literal terms only. These diagnostics measure match volume, not precision.
-- The public search checks names by substring. Section hits are optional leads for review.
WITH indexed AS (
    SELECT p.venue_id, g.id, g.item_name, g.section_name,
           CASE WHEN g.target_kind = 'variant' THEN g.content_name END AS variant
    FROM gold.current_menu g
    JOIN gold.price_index_placement p USING (subject_id, subject_kind, source_record_id)
    WHERE g.target_kind IN ('item', 'variant') AND g.price_state = 'priced'
), hits AS (
    SELECT q, venue_id, item_name ILIKE '%' || q || '%'
                OR coalesce(variant ILIKE '%' || q || '%', false) AS in_name,
           section_name ILIKE '%' || q || '%' AS in_section,
           item_name ~* ('\m' || q) OR coalesce(variant ~* ('\m' || q), false) AS at_word_start,
           item_name ~* ('\m' || q || 's?\M') OR coalesce(variant ~* ('\m' || q || 's?\M'), false) AS whole
    FROM indexed CROSS JOIN (VALUES ('latte'), ('tea'), ('rice'), ('taco'), ('breakfast taco')) t(q)
)
SELECT q, count(*) FILTER (WHERE in_name) AS name_hits,
       count(DISTINCT venue_id) FILTER (WHERE in_name) AS venues,
       count(*) FILTER (WHERE at_word_start) AS word_start_hits,
       count(*) FILTER (WHERE whole) AS word_or_plural,
       count(*) FILTER (WHERE in_section AND in_name IS NOT TRUE) AS section_only
FROM hits GROUP BY q ORDER BY q;

-- Sensitivity only. The production unit is the complete evidence array. The pipeline
-- embeds the price locator in the observation key. Check the effect of counting that
-- precise price once per source record when different dish names cite the same number.
-- Reject this comparison for datasets with ambiguous or missing locator matches.
WITH selected AS MATERIALIZED (
    SELECT g.id, g.currency_code, p.venue_id, g.source_record_id, g.price_page_id,
           g.price_source_kind, g.amount_minor, g.price_evidence_ids
    FROM gold.current_menu g
    JOIN gold.price_index_placement p USING (subject_id, subject_kind, source_record_id)
    WHERE g.target_kind IN ('item', 'variant') AND g.price_state = 'priced'
), locators AS MATERIALIZED (
    SELECT DISTINCT o.page_id, o.currency_code, o.amount_minor,
           split_part(o.observation_key, '|', -1) AS locator
    FROM menu.price_observation o
    JOIN (SELECT DISTINCT price_page_id FROM selected) x ON x.price_page_id = o.page_id
    WHERE o.price_state = 'priced'
), found AS (
    SELECT s.id, min(e.id) AS price_id, count(*) AS matches
    FROM selected s CROSS JOIN LATERAL unnest(s.price_evidence_ids) u(eid)
    JOIN bronze.evidence e ON e.id = u.eid
    JOIN locators l ON l.page_id = s.price_page_id AND l.amount_minor = s.amount_minor
                   AND l.currency_code = s.currency_code AND l.locator = e.locator
    GROUP BY s.id
), grouped AS (
    SELECT s.currency_code, s.venue_id, s.source_record_id, f.price_id,
           count(DISTINCT s.price_evidence_ids) AS arrays, min(s.amount_minor) AS amount,
           count(DISTINCT s.price_source_kind) AS streams, count(DISTINCT s.amount_minor) AS amounts
    FROM selected s JOIN found f ON f.id = s.id AND f.matches = 1
    GROUP BY 1, 2, 3, 4
), trial AS (
    SELECT currency_code, venue_id, count(*) AS price_locations,
           count(*) FILTER (WHERE arrays > 1) AS shared_prices,
           count(*) FILTER (WHERE arrays > 1 AND streams > 1) AS across_streams,
           count(*) FILTER (WHERE amounts <> 1) AS conflicts,
           percentile_disc(0.5) WITHIN GROUP (ORDER BY amount) AS median
    FROM grouped GROUP BY 1, 2
), original AS (
    SELECT currency_code, venue_id, count(*) AS complete_arrays,
           percentile_disc(0.5) WITHIN GROUP (ORDER BY amount) AS median
    FROM (
        SELECT currency_code, venue_id, source_record_id, price_evidence_ids, min(amount_minor) AS amount
        FROM selected GROUP BY 1, 2, 3, 4
    ) x GROUP BY 1, 2
), issues AS (
    SELECT currency_code, count(*) FILTER (WHERE f.matches IS DISTINCT FROM 1) AS unmatched_or_ambiguous
    FROM selected s LEFT JOIN found f ON f.id = s.id GROUP BY 1
)
SELECT currency_code, i.unmatched_or_ambiguous, sum(t.conflicts) AS conflicts,
       sum(o.complete_arrays) AS complete_arrays, sum(t.price_locations) AS price_locations,
       sum(t.shared_prices) AS shared_prices, sum(t.across_streams) AS across_streams,
       count(*) FILTER (WHERE o.median IS DISTINCT FROM t.median) AS different_venue_medians,
       max(abs(o.median - t.median)) AS largest_difference
FROM original o LEFT JOIN trial t USING (currency_code, venue_id)
JOIN issues i USING (currency_code) GROUP BY 1, 2;

ROLLBACK;
