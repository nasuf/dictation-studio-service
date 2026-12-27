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

## Cross-video reports

The Web page at /dictation/reports is the fourth rail destination. All paths below are relative to the
service prefix. All personal APIs require the learner's own JWT.

- GET /ai/listening-reports returns eligible and total progress by learning language, available reports,
  trial status and in-flight or retryable work. GET /ai/listening-reports/badge checks unread and pending
  work. These reads can pick up a missed milestone after an interruption or an upgrade.
- GET /ai/listening-reports/{id} returns one saved report and completed practice days. POST to its /read
  subresource marks it viewed. History and linked exercises stay available after the AI term ends.
- GET /ai/listening-reports/trend accepts language, days (7, 30 or 90) and optional level (1 through 5).
  Live UTC trends require AI access. The trial includes the saved series. Missing observations stay blank.
- POST /ai/listening-reports/{id}/clips selects exactly one of day, skill, word or evidence. The report
  must belong to the caller. The server rechecks public visibility and the original transcript edition.
  A plan prefers unattempted lines in the same cohort on transfer days and uses review lines if needed.
  POST /ai/listening-reports/{id}/complete requires the day and a new measured answer for each assigned line.
- POST /ai/listening-reports/retry takes the learning language. Explicit retries are limited to the latest
  failed generation with a one-minute cooldown and at most three claims including the initial attempt.
  Requests reuse the original cohort, time boundary and explanation language.

A video qualifies at five distinct original sentences. A transcription, a scored meaning retelling,
or a validated historical answer counts. The same sentence practised in two modes counts only once.
Different source languages never pool their counts. The first report needs five qualifying videos and 50
different sentence positions among them. If that happens at seven videos, the next report is due at twelve.
A syndicated video only counts once. An upgrade or first visit with older qualifying observations produces
one current report per eligible language, without buying a retrospective series of completions.

Migration 016 introduced the optional wrong_words contrasts, per-edition counters, report snapshots and practice
targets. Migration 017 extends the schema to include historical measurements, meaning points, separate
view progress and review receipts. Prior reports and days remain accessible. All new tables have RLS
enabled and the coverage views use the caller's permissions. No new credentials are required. During
a rollback keep the service compatible with the report_view key on listening_days.

A unique database constraint reserves a single trial across all languages of an account. A separate
milestone constraint deduplicates writes. Neither modifies single-video quotas or entitlements. A normal
generation sends aggregate measurements and up to three original terms to the configured model, with
an 850-token completion cap and no automatic model retries. Separate Web sessions reuse the result.
The site reserves at most 60 stage inference calls per rolling hour. A model outage, invalid response,
budget exhaustion or stale lease can produce a clearly identified data-only edition. A retry enriches the
same report. An empty failed job releases the trial reservation. Reading a report, replaying clips,
switching languages or periods, and marking a practice day complete require no additional inference.

## Returning learners and adaptive reports

The first authenticated badge check or report view starts one account-scoped archive scan. It can also
start when a qualifying submission arrives. There is no bulk provider backfill. A short-lived claim and
a bounded worker publish the results only after the entire import has succeeded. Expired or interrupted
imports can resume on the next check. A clean account with no saved material needs no worker.

The importer resolves saved answers against the learner's public, versioned subtitles. Empty, unavailable,
out-of-range or conflicting records are skipped. Word scoring uses the same bundled Web algorithms.
Run scripts/build_history_grader.sh with the Web repo as its optional argument after changing the Web
grader. The Docker image copies Node from the pinned base image. Only the fixed local grading script runs
and receives a JSON batch on standard input. Historical meaning exercises reuse existing graded points and
dimensions, with exact original-line checks and no retroactive scoring calls.

First attempts take precedence over saved answers. Historical scores contribute to eligibility, factual
summaries and training, but do not become first attempts or establish a time trend. The language used for
each generated report is the learner's explanation setting at creation. A semantic preview appears with
20 distinct graded retellings in at least two videos with five each. It uses no model calls or trial credit.

The last five qualified videos determine the preferred view. An independent word or semantic share of
70% selects that mode. Mixed work and verified paired practice can select the combined view.
Direct comparisons require at least five verified blind pairs. The saved views share one AI commentary.
GET /ai/listening-reports/{id}/recommendations?view=... uses only existing public catalogue data.
The clips and complete endpoints accept view. A skill request can also specify the drill mode.
Old untagged report days map to the original word view.

POST /ai/listening-reports/{id}/retell requires a previously graded report item. It returns a receipt
polled at GET /ai/listening-reports/retell/{ticket}. The server never edits the original retelling.
Same-answer cache hits, polling and failures do not spend a new successful review. Only explicit new
answers can trigger a single 900-token-capped scoring call without automatic retries. Limits are two new
scores per sentence, and 20 trial or 100 full scores per account in 30 rolling days. These are separate
from video and summary quotas. GET /ai/access exposes them as reportReview.

## What a report may conclude

Migration 021 adds `details` to first and saved answers: words, words left out in one stretch (four or more words, six
characters in Chinese and Japanese), words matched and attempted per skill, the types of difference, plays, the slowest
speed and whether the answer was a second listen. The client measures them (weakPoints.ts, differenceCauses.ts). The
server checks that the counts add up and otherwise keeps only the score. Rebuild history_grader.cjs after changing them.

- An answer with 40% or more left out is unfinished. It counts as practice and shows up under the type "gap", but it
  lowers no skill and does not count towards the 50 answers a first report needs.
- Skill rates count words that were attempted, not whole sentences. One video weighs at most as much as twice the usual
  number of sentences (at least ten). Intervals treat the words of one sentence as heard together.
- Below 50 complete answers from three videos a report names no weak skill. From 50 to 149 it does so as an early look
  (15 sentences with the skill), from 150 on without reservation (30 sentences). The skill also has to be clearly worse
  than the learner's other words. listening_diagnosis.py holds every threshold.
- Two periods are compared from 40 sentences on each side. A change inside the margin is shown as normal variation and
  does not move the recommended difficulty. A review score needs five reviews.
- The days of a plan take different sentences. They return only when no others are left.
- A due report starts when the learner leaves the video, finishes it, opens the reports page or pauses for 10 minutes.
  GET /ai/listening-reports/badge?left=1 says that the video was left.

"Second listen before reveal" is a switch on the dictation page, off by default. A first answer that differs is recorded,
the sentence plays again and the corrected answer is stored with details.second. It is neither a first attempt nor a
review, and only feeds the diagnosis. Voice answers in auto mode are revealed at once.

listening_imports.version records which grader measured an account's saved answers. After raising _VERSION in
listening_history.py each account is measured again on its next visit. Lines reviewed since then are left as they were.

The 40% line for an unfinished answer was checked on the same answers: anywhere from 30% to 60%, 380 to 416 of 485 count
as complete. Stretches were left out in 3% of the sentences up to 8 words and in 45% of those from 19 words.

## Where learners see the rules

- "How reports work" (ReportGuide.tsx) opens from the reports page and the review of one video. It lists the three kinds
  of review with their conditions, and the stages at 50 and 150 complete answers. GET /ai/listening-reports returns the
  limits as minSentences, minPerVideo, interval and stages.
- GET /ai/listening-reports/progress/{channel}/{video} feeds the hint beside a dictation. It never starts a report.
- The review of one video counts as the reports do: words inside a stretch left out are no single mistakes, and the types
  of difference come first. One attempt, named by the digest of its answers, is charged once even if it is measured in a
  new way later.
- GET /service/admin/analytics/listening, shown at /admin/listening, holds totals only: second listens per week, and how
  often new sentences had a type of difference in the 28 days before and after the first finished day on it.
