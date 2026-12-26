"""DashScope qwen3-asr-flash-realtime over a websocket: 16 kHz mono PCM16 in, live transcript out.

Turn detection is off: the browser decides when an utterance ends and we commit the audio buffer,
so a pause in the middle of a sentence doesn't end it.
"""
import asyncio
import base64
import json
import os
import uuid

MODEL = 'qwen3-asr-flash-realtime'
URL = f'wss://dashscope.aliyuncs.com/api-ws/v1/realtime?model={MODEL}'
SAMPLE_RATE = 16000
LANGUAGES = ('en', 'ja', 'zh', 'ko', 'de', 'es', 'fr')
SETUP_TIMEOUT_S = 10
# The route from the VPS to Beijing sometimes stalls a TCP/TLS handshake for 10 s or more while
# a fresh attempt connects in under a second, so give up on a slow handshake early and retry.
CONNECT_TIMEOUT_S = 3.5
CONNECT_ATTEMPTS = 3


class UpstreamError(Exception):
    pass


def _event(kind, **fields):
    return json.dumps({'event_id': 'evt_' + uuid.uuid4().hex, 'type': kind, **fields})


class Upstream:
    """One DashScope realtime session. Use Upstream.open(); iterate events() for what comes back."""

    def __init__(self, ws, language):
        self._ws = ws
        self.language = language

    @classmethod
    async def open(cls, language, api_key=None):
        from websockets.asyncio.client import connect

        api_key = api_key or os.environ.get('DASHSCOPE_API_KEY')
        if not api_key:
            raise UpstreamError('DASHSCOPE_API_KEY is not set')
        ws = await _connect(connect, api_key)
        upstream = cls(ws, language)
        try:
            await upstream._configure()
        except BaseException:
            await upstream.close()
            raise
        return upstream

    async def _configure(self):
        transcription = {'language': self.language} if self.language in LANGUAGES else {}
        await self._wait_for('session.created')
        await self._ws.send(_event('session.update', session={
            'modalities': ['text'], 'input_audio_format': 'pcm', 'sample_rate': SAMPLE_RATE,
            'input_audio_transcription': transcription, 'turn_detection': None}))
        await self._wait_for('session.updated')

    async def _wait_for(self, kind):
        async def wait():
            while True:
                event = json.loads(await self._ws.recv())
                if event.get('type') == kind:
                    return
                if event.get('type') == 'error':
                    raise UpstreamError(_error_message(event))
        try:
            await asyncio.wait_for(wait(), SETUP_TIMEOUT_S)
        except TimeoutError as e:
            raise UpstreamError(f'timed out waiting for {kind}') from e

    async def append(self, pcm):
        await self._ws.send(_event('input_audio_buffer.append', audio=base64.b64encode(pcm).decode('ascii')))

    async def commit(self):
        await self._ws.send(_event('input_audio_buffer.commit'))

    async def events(self):
        """Yield ('partial', text), ('final', text) and ('error', message) until the session closes."""
        from websockets.exceptions import ConnectionClosed

        try:
            async for raw in self._ws:
                event = json.loads(raw)
                kind = event.get('type')
                if kind == 'conversation.item.input_audio_transcription.text':
                    yield 'partial', f"{event.get('text') or ''}{event.get('stash') or ''}"
                elif kind == 'conversation.item.input_audio_transcription.completed':
                    yield 'final', event.get('transcript') or ''
                elif kind in ('error', 'conversation.item.input_audio_transcription.failed'):
                    yield 'error', _error_message(event)
        except ConnectionClosed:
            return

    async def close(self):
        try:
            await self._ws.close()
        except Exception:
            pass


async def _connect(connect, api_key):
    for attempt in range(CONNECT_ATTEMPTS):
        try:
            return await connect(URL, additional_headers={'Authorization': f'Bearer {api_key}'},
                                 open_timeout=CONNECT_TIMEOUT_S, close_timeout=3, proxy=None)
        except Exception as e:
            # A rejected handshake (bad key, quota) won't succeed on retry
            if type(e).__name__ == 'InvalidStatus' or attempt == CONNECT_ATTEMPTS - 1:
                raise UpstreamError(f'connect failed: {type(e).__name__}') from e


def _error_message(event):
    error = event.get('error')
    if isinstance(error, dict) and isinstance(error.get('message'), str):
        return error['message'][:200]
    return 'speech recognition failed'
