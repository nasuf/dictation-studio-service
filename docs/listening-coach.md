# Web listening coach

This release keeps the existing subscriptions, prices and trial sizes. The deploy job applies migrations
014 and 015 in order. They add measurement events, learner-specific report history and leases, linked word
contexts, joint answers and semantic quota reservations. The language check on video insights also accepts
Japanese and Korean. Existing answers, entitlements and caption versions stay in place. There is no
background regeneration or historical backfill and there are no new environment variables.

## Metering and inference

- GET /ai/access exposes the current limits for the comparison cards. The Web UI can still read an older
  response. The add-on is sold to eligible existing lifetime members. New lifetime orders still grant both
  entitlements. Ordinary dictation and re-dictation have the same access rules as before.
- GET /ai/insights/{channel}/{video}?cachedOnly=1 returns idle on a cache miss. The ordinary request starts
  shared work when the learner asks for a guide or starts practising. Content is shared by caption version
  and explanation language. Simplified and Traditional Chinese share one generation. A cold guide normally
  uses one overview and one call per ten lines, plus the existing optional topic classification. The
  generator permits one retry for transient failures. Old rows receive time links and review prompts from
  the existing subtitles and words. Shared guides support English and Japanese source videos.
- POST /ai/dictation-summary/{channel}/{video} accepts the existing fields plus the caption version, score,
  indexed examples, skill denominators and a digest of all submitted answers. At most 12 contrasts and
  two matched lines are used. An automatic request from a trial user checks only their saved report.
  A background request may return a pending fingerprint. Read it with GET /ai/coach/reports/{fingerprint}
  using the same authenticated account. A successful new report and its single usage row are atomic.
  History, retries of an identical completed report and checks with insufficient evidence are free.
- POST /ai/semantic/{channel}/{video}/joint accepts a blind batch of up to five new retellings with their
  word measurements. It shares ordinary semantic grading, stored meaning points and the per-video quota.
  Use GET /ai/semantic/{channel}/{video}?joint=1 for the paired view. A retry only reclaims unanswered work.
  A new video's first successful scoring consumes one slot, including its semantic summaries.
- POST /user/missed-words accepts an optional context with channelId, videoId, transcriptVersion and items
  containing word, index and typed. POST /ai/glossary with includeContexts returns accessible source examples.
  The term, previous answer, caption reference and language-specific sense are shown together when available.

## Reading learning data

- POST /ai/coach/attempts/{channel}/{video} accepts up to 32 events. An event carries a unique ID, index,
  units, score, skills, error categories and review state. Metrics are client measurements and never grant
  paid access. The first observed answer and subsequent reviews are distinct. The regular progress record
  remains the source for resuming dictation. Captions are referenced by edition, never silently remapped.
- GET /ai/coach/profile accepts days (7, 30 or 90), language, level and offset. Counts are by sentence for
  each skill, and a sentence can have several skills. Word accuracy is weighted by comparable units.
  Semantic dimensions are normalized from the three-point rubric. Only first answers are compared with
  the preceding window. The report archive is paged separately in groups of 20, including after expiry.
- GET /ai/coach/drills chooses recent unresolved sentences and public same-language examples when available.
  The 5, 10 and 15 minute choices estimate practice at roughly one minute per item. Actual length depends
  on available clips and learner pace. A new submission is tracked separately from normal saved progress.
  GET /service/recommendations/{channel}/{video}?skill=... uses observed cues in captions to rank public,
  unfinished videos within the existing difficulty groups. Neither selection path calls the model.

## Verification

Use an isolated local PostgreSQL database named ds_test for pytest. The fixtures recreate the test schemas.
Run the service suite with python -m pytest -q and the Web suite with npm test. Check both authentication and
ownership before inspecting any personal material. For rollback, serve the previous Web build first and keep
the additive schema and all existing learner data. Retain a service version that understands any new language
choices, or temporarily restrict new choices while rolling the service forward.
