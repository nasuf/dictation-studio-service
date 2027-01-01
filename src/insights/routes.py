"""HTTP layer for /ai: video insights and the user's AI access. The logic lives in insights/service.py."""
import logging

from flask import request
from flask_jwt_extended import get_jwt_identity, jwt_required
from flask_restx import Namespace, Resource

from content.errors import ContentError
from insights import coach, semantic_service, service, summary
from insights import listening_reports, listening_repository, semantic_review
from insights.generator import GenerationError
from insights.summary import SummaryQuotaError
from payments import entitlements
from shadowing import tokens
from users import explanation_language

logger = logging.getLogger(__name__)

ai_ns = Namespace('ai', description='AI features: video insights and the word glossary')


def _explanation_language(email):
    """The language the user reads explanations in (users/explanation_language.py)."""
    return explanation_language.for_email(email) or 'en'


@ai_ns.route('/insights/<string:channel_id>/<string:video_id>')
class VideoInsights(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 404: 'Video not found', 500: 'Server Error'})
    def get(self, channel_id, video_id):
        """The video's overview and sentence analysis in the user's explanation language, trimmed to their
        AI access. cachedOnly=1 returns 'idle' for a cache miss, with no generation.
        Otherwise the first request starts generation. Poll 'generating' until 'ready' or 'failed'."""
        try:
            email = get_jwt_identity()
            return service.get_video_insights(email, channel_id, video_id, _explanation_language(email),
                                              cached_only=request.args.get('cachedOnly') == '1'), 200
        except ContentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error getting insights for {channel_id}/{video_id}: {str(e)}")
            return {"error": "An error occurred"}, 500


@ai_ns.route('/insights/<string:channel_id>/<string:video_id>/unlock-overview')
class UnlockOverview(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 403: 'Free videos used up', 404: 'Video not found',
                          500: 'Server Error'})
    def post(self, channel_id, video_id):
        """Spend one of the free videos on this one (free if it is open already, or with full AI access)."""
        try:
            email = get_jwt_identity()
            result: dict = service.get_video_insights(email, channel_id, video_id, _explanation_language(email),
                                                unlock_overview=True)
            if result.get('status') == 'generating':
                return result, 202
            if 'access' in result and not result['access']['overview']['allowed']:
                return result, 403
            return result, 200
        except ContentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error unlocking overview for {channel_id}/{video_id}: {str(e)}")
            return {"error": "An error occurred"}, 500


@ai_ns.route('/glossary')
class Glossary(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 500: 'Server Error'})
    def post(self):
        """Meanings of the given words (the missed-words notebook) taken from the analyzed videos."""
        body = request.get_json(silent=True)
        words = body.get('words') if isinstance(body, dict) else None
        if not isinstance(body, dict) or not isinstance(words, list):
            return {"error": "Expected a 'words' array"}, 400
        try:
            email = get_jwt_identity()
            return service.get_glossary(email, words, _explanation_language(email),
                                        include_contexts=body.get('includeContexts') is True), 200
        except Exception as e:
            logger.error(f"Error getting the glossary: {str(e)}")
            return {"error": "An error occurred"}, 500


@ai_ns.route('/dictation-summary/<string:channel_id>/<string:video_id>')
class DictationSummary(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 403: 'Quota used up',
                          404: 'Video not found', 503: 'Unavailable'})
    def post(self, channel_id, video_id):
        """An AI-written summary of the user's attempt, in their explanation language. Counts one use.
        Body: {wrong: [{correct, typed}], weakPoints: {key: count}, and optionally leftOut and writtenWrong
        (word counts) and weakPointsLeftOut: {key: how many of its words were left out}}"""
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return {"error": "Invalid report"}, 400
        wrong, weak_points = body.get('wrong', []), body.get('weakPoints', {})
        if not isinstance(wrong, list) or not isinstance(weak_points, dict):
            return {"error": "Expected 'wrong' to be an array and 'weakPoints' an object"}, 400
        examples: list[dict] = [{'correct': str(w.get('correct', ''))[:500], 'typed': str(w.get('typed', ''))[:500]}
                 for w in wrong[:summary.MAX_WRONG_SENTENCES] if isinstance(w, dict)]
        if 'answered' in body:
            for row, raw in zip(examples, (v for v in body['wrong'] if isinstance(v, dict))):
                row.update(index=raw.get('index'), impact=raw.get('impact') is True)
        weak_points = {str(k): v for k, v in weak_points.items() if k in summary.WEAK_POINTS and type(v) is int and 0 < v <= 100000}
        counts = {name: body.get(field) for name, field in (('left_out', 'leftOut'), ('written_wrong', 'writtenWrong'))}
        mistakes: dict = {name: v for name, v in counts.items() if isinstance(v, int) and not isinstance(v, bool) and v >= 0}
        left_out_by = body.get('weakPointsLeftOut')
        if isinstance(left_out_by, dict):
            mistakes['weak_points_left_out'] = {str(k): v for k, v in left_out_by.items()
                                                if str(k) in weak_points and type(v) is int and 0 <= v <= weak_points[k]}
        try:
            email = get_jwt_identity()
            return service.summarize_dictation(email, channel_id, video_id, examples, weak_points,
                                               _explanation_language(email), mistakes, body), 200
        except SummaryQuotaError as e:
            return {"error": "Dictation summary quota used up", "quota": e.quota}, 403
        except ContentError as e:
            return {"error": e.message}, e.status
        except GenerationError as e:
            logger.error(f"Dictation summary unavailable: {e}")
            return {"error": "The summary is unavailable"}, 503
        except Exception as e:
            logger.error(f"Error summarizing a dictation: {type(e).__name__}")
            return {"error": "An error occurred"}, 500


@ai_ns.route('/dictation-summary-quota')
class DictationSummaryQuota(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 500: 'Server Error'})
    def get(self):
        """The dictation-summary quota as it stands, without using any."""
        try:
            return entitlements.ai_quota(get_jwt_identity(), service.SUMMARY_KIND), 200
        except Exception as e:
            logger.error(f"Error getting the summary quota: {type(e).__name__}")
            return {"error": "An error occurred"}, 500


def _semantic_error(e):
    if isinstance(e, SummaryQuotaError):
        return {"error": "Dictation summary quota used up", "summaryQuota": e.quota}, 403
    if isinstance(e, semantic_service.SemanticQuotaError):
        return {"error": "Semantic dictation quota used up", "quota": e.quota}, 403
    if isinstance(e, semantic_service.SemanticInputError):
        return {"error": str(e)}, 400
    if isinstance(e, ContentError):
        return {"error": e.message}, e.status
    logger.error(f"Semantic dictation error: {type(e).__name__}: {e}")
    return {"error": "An error occurred"}, 500


@ai_ns.route('/semantic/<string:channel_id>/<string:video_id>')
class SemanticSession(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 404: 'Video not found'})
    def get(self, channel_id, video_id):
        """The user's semantic dictation of a video: their retellings with the AI scores so far, the overall
        summary, and the quota. Poll while an answer is 'scoring' or the summary is 'generating'."""
        try:
            email = get_jwt_identity()
            result = semantic_service.get_session(email, channel_id, video_id,
                                                  joint_view=request.args.get('joint') == '1')
            if request.args.get('joint') == '1':
                result['seen'] = sorted(semantic_service.seen_indexes(email, channel_id, video_id,
                                                                     result['transcriptVersion']))
            return result, 200
        except Exception as e:
            return _semantic_error(e)


@ai_ns.route('/semantic/<string:channel_id>/<string:video_id>/answers')
class SemanticAnswer(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 403: 'Quota used up',
                          404: 'Video not found'})
    def post(self, channel_id, video_id):
        """Store the retelling of one sentence. Body: {index, retelling}. Every 5 waiting retellings are
        scored in the background. Returns the session."""
        body = request.get_json(silent=True) or {}
        index, retelling = body.get('index'), body.get('retelling')
        if not isinstance(index, int) or isinstance(index, bool) or not isinstance(retelling, str):
            return {"error": "Expected 'index' to be an integer and 'retelling' a string"}, 400
        try:
            email = get_jwt_identity()
            return semantic_service.save_answer(email, channel_id, video_id, index, retelling,
                                                _explanation_language(email), body.get('transcriptVersion')), 200
        except Exception as e:
            return _semantic_error(e)


@ai_ns.route('/semantic/<string:channel_id>/<string:video_id>/summary')
class SemanticSummary(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 400: 'Too few sentences retold', 401: 'Unauthorized',
                          403: 'Quota used up', 404: 'Video not found'})
    def post(self, channel_id, video_id):
        """Score the retellings left and write the overall summary in the background, in the user's
        explanation language. Needs at least half the sentences retold. Returns the session."""
        try:
            email = get_jwt_identity()
            return semantic_service.request_summary(email, channel_id, video_id, _explanation_language(email)), 200
        except Exception as e:
            return _semantic_error(e)


@ai_ns.route('/semantic-quota')
class SemanticQuota(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 500: 'Server Error'})
    def get(self):
        """The semantic dictation quota (videos) as it stands, without using any."""
        try:
            return entitlements.ai_quota(get_jwt_identity(), semantic_service.QUOTA_KIND), 200
        except Exception as e:
            logger.error(f"Error getting the semantic quota: {type(e).__name__}")
            return {"error": "An error occurred"}, 500


@ai_ns.route('/access')
class AiAccess(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 500: 'Server Error'})
    def get(self):
        """How the user gets AI features: membership, ai_pack, admin, or null (trial)."""
        try:
            email = get_jwt_identity()
            source = entitlements.ai_access(email)
            return {"full": source is not None, "source": source,
                    "reportReview": semantic_review.LIMITS,
                    "aiPackExpireTime": entitlements.ai_expire_time(email),
                    "limits": {k: {"trial": v[0], "full": v[1]} for k, v in entitlements.AI_LIMITS.items()},
                    "trial": {"videos": entitlements.FREE_DICTATION_LIMIT,
                              "glossaryWords": entitlements.FREE_GLOSSARY_WORDS}}, 200
        except Exception as e:
            logger.error(f"Error getting AI access: {str(e)}")
            return {"error": "An error occurred"}, 500


@ai_ns.route('/usage')
class AiUsage(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 500: 'Server Error'})
    def get(self):
        """What the user has used of every AI allowance, and when it starts again."""
        try:
            return entitlements.ai_usage(get_jwt_identity()), 200
        except Exception as e:
            logger.error(f"Error getting the AI usage: {type(e).__name__}: {e}")
            return {"error": "An error occurred"}, 500


@ai_ns.route('/voice-quota')
class VoiceQuota(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 500: 'Server Error'})
    def get(self):
        """The voice-input quota as it stands, without using any (shown before the first answer)."""
        try:
            return entitlements.ai_quota(get_jwt_identity(), tokens.QUOTA_KIND), 200
        except Exception as e:
            logger.error(f"Error getting the voice quota: {type(e).__name__}")
            return {"error": "An error occurred"}, 500


@ai_ns.route('/voice-token')
class VoiceToken(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 403: 'Quota used up', 503: 'Unavailable'})
    def post(self):
        """A short-lived token for one voice-input utterance, streamed from the browser to DashScope.
        Counts one use of the voice-input quota."""
        headers = {'Cache-Control': 'no-store'}
        try:
            credentials, quota = tokens.issue(get_jwt_identity())
        except tokens.TokenError as e:
            logger.error(f"Voice token unavailable: {e}")
            return {"error": "Voice input is unavailable"}, 503, headers
        except Exception as e:
            logger.error(f"Error issuing a voice token: {type(e).__name__}")
            return {"error": "An error occurred"}, 500, headers
        if credentials is None:
            return {"error": "Voice input quota used up", "quota": quota}, 403, headers
        return {**credentials, "quota": quota}, 200, headers


@ai_ns.route('/coach/profile')
class CoachProfile(Resource):
    @jwt_required()
    def get(self):
        try:
            return coach.profile(get_jwt_identity(), request.args)
        except Exception as exc:
            return _semantic_error(exc)


@ai_ns.route('/coach/drills')
class CoachDrills(Resource):
    @jwt_required()
    def get(self):
        try:
            return coach.drills(get_jwt_identity(), request.args)
        except Exception as exc:
            return _semantic_error(exc)


@ai_ns.route('/coach/attempts/<string:channel_id>/<string:video_id>')
class CoachAttempts(Resource):
    @jwt_required()
    def post(self, channel_id, video_id):
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return {'error': 'Invalid measurements'}, 400
        try:
            return coach.record(get_jwt_identity(), channel_id, video_id, data)
        except Exception as exc:
            return _semantic_error(exc)


@ai_ns.route('/semantic/<string:channel_id>/<string:video_id>/joint')
class JointAnswers(Resource):
    @jwt_required()
    def post(self, channel_id, video_id):
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return {'error': 'Invalid measurements'}, 400
        email = get_jwt_identity()
        try:
            return semantic_service.joint(email, channel_id, video_id, data, _explanation_language(email))
        except Exception as exc:
            return _semantic_error(exc)


@ai_ns.route('/coach/reports/<string:fingerprint>')
class CoachReport(Resource):
    @jwt_required()
    def get(self, fingerprint):
        try:
            return service.read_report(get_jwt_identity(), fingerprint)
        except Exception as exc:
            return _semantic_error(exc)


# A report ticket is scoped to its authenticated owner. The client never sends
# aggregate statistics, free/paid flags, model prompts, or a requested milestone.


def _listening_call(fn, *args):
    try:
        return fn(get_jwt_identity(), *args)
    except ContentError as exc:
        return {'error': exc.message}, exc.status
    except Exception as exc:
        logger.error("Listening report unavailable (%s): %s", fn.__name__, type(exc).__name__)
        return {'error': 'Listening report unavailable'}, 500


@ai_ns.route('/listening-reports')
class ListeningReports(Resource):
    @jwt_required()
    def get(self):
        return _listening_call(listening_reports.overview)


@ai_ns.route('/listening-reports/badge')
class ReportBadge(Resource):
    @jwt_required()
    def get(self):
        return _listening_call(listening_reports.badge, request.args)


@ai_ns.route('/listening-reports/progress', '/listening-reports/progress/<string:channel_id>/<string:video_id>')
class ReportProgress(Resource):
    @jwt_required()
    def get(self, channel_id=None, video_id=None):
        return _listening_call(listening_reports.progress, channel_id, video_id)


@ai_ns.route('/listening-reports/trend')
class ListeningTrend(Resource):
    @jwt_required()
    def get(self):
        return _listening_call(listening_reports.trend, request.args)


@ai_ns.route('/listening-reports/retry')
class RetryListeningReport(Resource):
    @jwt_required()
    def post(self):
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or data.get('language') not in listening_reports.LANGUAGES:
            return {'error': 'Invalid learning language'}, 400
        return _listening_call(listening_reports.overview, data['language'])


@ai_ns.route('/listening-reports/<int:report_id>')
class ListeningReport(Resource):
    @jwt_required()
    def get(self, report_id):
        return _listening_call(listening_reports.detail, report_id, request.args.get('language'))


@ai_ns.route('/listening-reports/<int:report_id>/read')
class ReadListeningReport(Resource):
    @jwt_required()
    def post(self, report_id):
        if not listening_repository.mark_read(get_jwt_identity(), report_id):
            return {'error': 'Report not found'}, 404
        return {'read': True}


@ai_ns.route('/listening-reports/<int:report_id>/clips')
class ReportClips(Resource):
    @jwt_required()
    def post(self, report_id):
        return _listening_call(listening_reports.clips, report_id, request.get_json(silent=True))


@ai_ns.route('/listening-reports/<int:report_id>/complete')
class ReportDay(Resource):
    @jwt_required()
    def post(self, report_id):
        return _listening_call(listening_reports.complete, report_id, request.get_json(silent=True))


@ai_ns.route('/listening-reports/<int:report_id>/recommendations')
class ReportRecommendations(Resource):
    @jwt_required()
    def get(self, report_id):
        return _listening_call(listening_reports.recommendations, report_id, request.args.get('view'))


@ai_ns.route('/listening-reports/<int:report_id>/retell')
class ReportRetell(Resource):
    @jwt_required()
    def post(self, report_id):
        return _listening_call(semantic_review.submit, report_id, request.get_json(silent=True))


@ai_ns.route('/listening-reports/retell/<int:ticket>')
class ReviewReceipt(Resource):
    @jwt_required()
    def get(self, ticket):
        return _listening_call(semantic_review.receipt, ticket)
