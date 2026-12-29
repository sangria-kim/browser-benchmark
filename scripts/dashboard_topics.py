"""Classify dashboard topics only. Never change a feature or its evidence."""
import re


# Match the subject, not substrings like "shaping", IDs, URLs or API metadata.
_API = re.compile(r'(?<![a-z0-9_])apis?(?![a-z0-9_])|\b(?:FileAPI|NPAPI)\b', re.I)
_REFERENCE = re.compile(
    r'(?:개별|상세|응답|출처)\s*API|API\s*(?:키|key|응답(?!\s*(?:형식|스키마|필드|타입|유형)\s*(?:변경|추가|제거))|호출 오류|문서 링크)|'
    r'API(?:를|로|에|와)?\s*(?:통해|이용|활용|사용해|사용한|사용하는|기반|연동|의존|따라|언급|참조)|'
    r'API로\s+.+(?:공유|저장|열기|보기|찾기|번역|검색|요약|보내기|표시)|'
    r'\b(?:using|powered by|built on|backed by)\b[^.]*?\bAPIs?\b|\bAPI[- ]based\b|'
    r'[(（][^()（）]*\bAPIs?(?:를)?\s*(?:사용|적용|활용|이용)[)）]|'
    r'\b(?:share|save|translate|open|send|copy|paste|preview|summarize)\b.+?\bwith (?:the )?[^.]*?\bAPIs?\b|'
    r'(?:토글|설정 화면|버튼|메뉴|대화상자|표시|알림창|안내|개선|\b(?:toolbar|button(?! mode)|settings|dialog|toggle|menu|UI)\b)'
    r'.*?(?<![a-z0-9_])APIs?(?![a-z0-9_])|'
    r'\bvia (?:the )?[^.]+ APIs?(?:$|[),])|'
    r'(?:개선|추가|지원|기능|변경|버튼|공유|보기|저장|탐색|로그인|검색)\s*[(（][^)]*API[)）]|'
    r'APIs?(?![a-z0-9_]).*?(?:설정 화면|안내 문구|권한 요청 창|버튼 추가|toolbar|settings page)',
    re.I,
)

# Reviewed platform interfaces whose names often omit "API". Limit matches to
# the interface change itself. Inspector views of WebGPU, for example, stay visible.
_INTERFACE = re.compile(
    r'\b(?:CSS Typed Object Model|CSSOM View geometry utilities|CSSSupportsRule|CSSMediaRule|'
    r'CSSContainerRule|DOMException|DataTransferItemList|QuotaExceededError|IntersectionObserver|'
    r'NavigationTransition|CloseWatcher|RTCIceCandidatePair|RTCSessionDescriptionInit|RTCError|'
    r'AudioContext|AudioWorklet|CanvasToneMapping|InputEvent|CustomEffect|ImageDecoder|'
    r'SanitizerConfig|FileSystemHandle|WebDriver BiDi|WebMCP|WebCodecs|GPUPipelineError|'
    r'Intl\.PluralRules|extensionTypes|runtime\.PlatformArch)(?![a-zA-Z0-9_])|'
    r'\b(?:navigator|document|window|chrome|browser|history|[A-Z][a-zA-Z0-9]+)\.(?!(?:com|org|net|js)\b)[a-zA-Z_$]\w*|'
    r'\b[a-z]+[A-Z][a-zA-Z0-9]*\(\)|'
    r'\b(?:fetch|alert|confirm|prompt)\(\)|\b\w+(?:\.|::)\w+\(\)|'
    r'^(?:WebGPU(?! WGSL 언어)|WebTransport|WebXR|WebUSB|Web Bluetooth|Web NFC|Async Clipboard|WebNN|WebSocket)\b|'
    r'\b[A-Z]\w*(?:: (?:updated|new))? [Cc]onstructors?\b|'
    r'\b(?:[A-Z]\w*[A-Z]\w*|Blob|Selection|Console|Array|Set|DeviceOrientation Event) (?:[Ii]nterfaces?|[Mm]ethods?)\b|'
    r'\b(?=\w*[a-z])[A-Z]\w*[A-Z]\w* (?:\w+\(\)|(?:promise-based|legacy|unprefixed) methods?)|'
    r'^Constructor for [A-Z]\w+$|WebAuthn 교차 기기 대체 URL|'
    r'\b(?:URLPattern|URLSearchParams|RTCPeerConnection|'
    r'MediaStreamTrack|RTCRtpReceiver|DeviceOrientationEvent|DeviceMotionEvent|'
    r'getComputedStyle|KeyframeEffect|EventTiming|TextMetrics|ImageCapture)\b|'
    r'^(?:Promise-based )?(?:PaymentRequest|getUserMedia|MediaRecorder|matchMedia|'
    r'RTCRtpSender|RTCIceTransport|RTCDtlsTransport|ReportingObserver|ImageBitmap|'
    r'requestStorageAccessFor|requestIdleCallback|showModalDialog|postMessage|FileReader|'
    r'FileWriter|BroadcastChannel|EventSource|WebSocketStream|queueMicrotask)$|'
    r'\bgetUserMedia (?:audio )?constraints?\b|'
    r'Fetch (?:요청 본문 스트리밍|스트리밍 업로드)|OffscreenCanvas|'
    r'(?:공유 워커에서 전용 워커|SharedWorker에서 Dedicated Worker)|'
    r'웹 확장 메시지의 구조화 복제|파일 시스템 핸들 직렬화|확장 저장소 접근 수준 설정|'
    r'웹·확장에서 로컬 모델을 호출하는 WebAI|같은 출처 웹앱 사이의 사용자 지정 데이터 복사·붙여넣기|'
    r'WebAssembly 예외의 스택 추적|unload 이벤트 지원 제거|pagehide·visibilitychange·unload'
)
# Only specific operations from the same card's excerpt, never a page-wide
# search for the word API or a match on proposal/rollout status.
_OPERATION = re.compile(
    r'^(?:Added support for|New support for|Implemented|Added|Removed|Deprecated) (?:the )?'
    r'(?:[A-Z][a-zA-Z.]* ){0,5}APIs?\b|'
    r'Added support for (?:requesting OpenID4VP credentials with the Digital Credentials API|'
    r'HighlightRegistry\.highlightsFromPoint\(\)|scripting\.ExecutionWorld|setAccessLevel\(\)|'
    r'extensions to inject content scripts scoped to the page)|'
    r'Adds a `shadowRoots` sequence to `StartViewTransitionOptions`|'
    r'Developers can use getBoxQuads\(\)|^getDisplayMedia\(\) now restores|'
    r'Firefox now fires mousedown , mouseup , and auxclick events|'
    r'Web apps can specify the URL to open when a user clicks a notification'
)

# A value supplied by an API can change even when the feature title names
# only the value. Require a change to the output itself, not its use in a UI.
_OUTPUT = re.compile(
    r'\b(?:returned|provided|emitted) by (?:the )?(?:[\w.-]+ ){0,6}APIs? '
    r'(?:(?:will|now|has|have|is|are|be) )*(?:chang\w*|replac\w*|switch\w*|become\w*|expir\w*|no longer)\b|'
    r'\bAPI (?:(?:will (?:now )?|now |no longer )returns?\b|returns? [^.]{1,80} instead of )|'
    r'\b(?:changes?|updates?|removes?|adds?) (?:the )?(?:return type|response (?:format|schema|fields?)) of (?:the )?(?:[\w.-]+ ){0,6}API\b|'
    r'\bAPI(?:가|에서)\s*반환하는\s*(?:\S+\s+){0,4}(?:URL|링크|값|필드|형식|타입)(?:을|를|이|가)?\s*(?:변경|전환|삭제|추가)|'
    r'\b(?:fixed|changed|updated) (?:randomized )?(?:navigator|window|document)\.\w+ (?:values?|return type)\b',
    re.I)


def _output_change(text):
    # The stored excerpt may retain only the label and opening '(' of a link.
    text = re.sub(r'\[([^]\n]+)\]\((?:https?://[^\s)]*\))?', r'\1', text)
    for part in text.split(' · '):
        first = re.split(r'(?<=[.!?])\s+', ' '.join(part.split()), maxsplit=1)[0]
        change = _OUTPUT.search(first)
        if change and not _INDIRECT.search(first[:change.start()]):
            return True
    return False


# Only use an individual ChromeStatus definition, never a release summary that
# could describe adjacent features. A reference within a sentence is insufficient.
_DEFINITION = re.compile(
    r'^(?:an? |this |the )?(?:[\w/.\x60()\x27-]+ ){0,5}APIs?\b|'
    r'\b(?:this API|(?:are|is) (?:[\w-]+ )?APIs?|API now (?:enforces|supports)|'
    r'(?:removed from|exposing|support .{1,70} in) the [\w -]+ API)\b|'
    r'\b(?:is|are|defines?|provides?|introduces?|creates?|exposes?|adds?) '
    r'(?:an?|the|some) (?:[\w,-]+ ){0,5}APIs?\b|'
    r'\b(?:adds?|removes?|deprecates?|changes?|enhances?|extends?|expands?|'
    r'exposes?|defines?|provides?|introduces?|enables?|implementation of|'
    r'integrates?|stop exposing|requires? a secure context for|allows?)\b.{0,140}?\bAPIs?\b',
    re.I)
_INDIRECT = re.compile(
    r'\b(?:according to|uses?|using|via|through|with|based on|associated with|'
    r'leverages?|instead of|toolbar|menu|UI|button|dialog|settings|HTML element|or APIs)\b', re.I)
_MEMBER = re.compile(
    r'\b(?!(?:macOS|iOS|iPadOS|commonName|foreignObject|preserveAspectRatio|'
    r'edgeMode|iFrames?|savedTabGroups|prefetchCache|prerenderCache)\b)[a-z]{2,}[A-Z]\w+\b')
_IDL = re.compile(
    r'(?<!-)\b(?:(?:Web\s*)?IDL|constructors?|getters?|setters?|superinterface)\b|'
    r'(?<!user )(?<!network )(?<!phone )\binterfaces?\b|'
    r'(?<!-)(?<!payment )\bmethods?\b|'
    r'\bevent handler attributes?\b', re.I)
# Names of IDL types in single-feature platform records. Keep these out of
# general browser titles, where product UI can refer to a platform capability.
_IDL_TYPE = re.compile(
    r'\b(?:RTC[A-Z]\w+|[A-Z]\w+(?:Events?|Observer|ObserverInit|GlobalScope|'
    r'Controller|EncoderConfig|DecoderConfig|NodeList|ArrayBuffer|ArrayBuffers)|'
    r'HTMLCanvasElement|HTMLCollection|FileReaderSync|XMLHttpRequest|'
    r'CSSStyleDeclaration|CSSStyleValue|CSSPseudoElement|CSSPageRule|DOMTokenList|'
    r'EventTarget|GlobalEventHandlers|MessagePort|AbstractRange|ImageBitmap|ImageEncodeOptions|'
    r'MediaRecorder|MediaMetadata|MediaDevices|VideoEncoder|SerialPort|ClipboardItem|'
    r'PaymentManager|PaymentRequest|AccessHandle|LaunchParams|OfflineAudioContext|'
    r'PerformanceResourceTiming|EditContext|LanguageDetector|WebHID|WebAudio|WebGL|'
    r'WebGPU|WebVR|WebXR|WebTransport|Web Serial|Web USB)\b')
_PLATFORM_TYPE = re.compile(
    r'^(?:Blob|URL|Beacon|Geolocation|Worklets|AsyncContext|ShadowRealm|OpaqueRange|'
    r'Float16Array|VisibilityStateEntry|CapturedSurfaceResolution|JitterBufferDelayHint|'
    r'PaymentDetailsInitId|NavigationActivation|AudioVideoTracks|Typed Arrays|KV storage|'
    r'getMemoryEstimateUASpecific|PushSubscriptionChange|XRVisibilityMaskChange|'
    r'Pointerrawupdate|[A-Z]\w+Event)$')

# These operations are specific to one ChromeStatus feature, never to the
# page-wide text of a release note. JS return types and API fields are subjects.
_PLATFORM_CONTRACT = re.compile(
    r'\b(?:[\w.]+\.\w+|\w+\(\)|method|attribute|methods in \w+ and \w+) '
    r'(?:(?:now|would|will) )?returns? (?:a |an |the )?(?:\w+ object|Promise|list|Unicode serialization)\b|'
    r'\breturned (?:dictionary|object) of \w+\.\w+\(\)|'
    r'\b(?:buckets the result of the .{1,50} API|API to return distinct errors|'
    r'data field to return a .{1,30} DOMException|return structured JSON objects instead of|'
    r'credential payload returned from the browser|exposed via the \w+ API|'
    r'new type of report available via the Reporting API|'
    r'adds? (?:a|the) (?:read-only )?(?:\w+ )?(?:field|property|attribute) to (?:the )?(?:'
    r'(?-i:[A-Z]\w*[A-Z]\w*)|\w+ interface)|'
    r'expose PerformanceResourceTiming\.\w+|in PerformanceResourceTiming, expose|'
    r'new [\x60\w]+ parameter(?:\[\d+\])? in WebAuthn requests|'
    r'adds? a new interface called|parameter to the \w+\.\w+\(\) JavaScript API|'
    r'now supports Web Serial API|exposes? (?:a |several )?WebDriver commands?)\b', re.I)


def _platform_api(title, definition):
    if not definition:
        return False
    # Web IDL members frequently omit parentheses in platform feature names.
    # Require the source to confirm the identifier, not just a mixed-case word.
    # Skip only metadata sentences. A second sentence in an ordinary feature
    # description can mention a supporting API without changing the subject.
    summary = re.sub(r'^(?:(?:Chrome status:|(?:Previously|Formerly) (?:named|known as))'
                     r' [^.]+\.\s+)+', '', definition, flags=re.I)
    first = re.split(r'(?<=[.!?])\s+', summary, maxsplit=1)[0].replace('[', '')
    if re.search(r'and interactive form|<audio>|^Layered APIs|[|]API value|browser UI', first, re.I):
        return False
    if re.search(r'\bThis feature lets users\b', summary, re.I):
        return False
    if _output_change(summary) or _PLATFORM_CONTRACT.search(summary):
        return True
    if (re.match(r'^Remove [a-z]\w+ (?:in|from) [A-Z]\w+', title)
            and first.startswith('The attribute ')):
        return True
    if _PLATFORM_TYPE.fullmatch(title) or _IDL.search(title) or _IDL_TYPE.search(title):
        return True
    # Scope shorthand such as "dtmf attribute" to a named interface.
    if (re.search(r'\b[A-Z]\w*[a-z]\w*[A-Z]\w*\b', title)
            and re.search(r'\b(?:attributes?|property|properties|callback|arguments?)\b', title)):
        return True
    for member in _MEMBER.findall(title):
        if member.lower() in summary.lower():
            return True
    if re.search(r'\b(?:static method|IDL attribute|dictionary (?:member|object)|'
                 r'Provides an interface|[A-Z]\w*[A-Z]\w* interface|'
                 r'[a-z]\w*\(\) method|[A-Z]\w+\.prototype|'
                 r'(?:Adds?|Exposes?) (?:a |an )?\w+ (?:option|attribute) to [A-Z]\w+)\b|'
                 r'^\w+\.\w+\(\)|\bby exposing [\w -]+ API\b', first):
        return True
    match = _DEFINITION.search(first)
    return bool(match and not _INDIRECT.search(first[:match.end()]))


def platform_summary(title, sources):
    """Require the exact subject and use the already-resolved revision."""
    if len(sources) == 1:
        source = sources[0]
        if source.get('source_id') == 'chrome-platform-status' and source.get('title') == title:
            return source.get('summary') or ''
    return ''


def api_topic(*titles, excerpt='', definition=''):
    """Prefer explicit UI context over an incidental interface name."""
    titles = [re.sub(r'https?://\S+', '', t) for t in titles if t]
    for title in titles:
        if re.search(r'Web Inspector|Canvas 탭|Canvas 녹화|WebMCP 페이지 도구 사용', title):
            return False
        if _REFERENCE.search(title):
            return False
    return any(_API.search(t) or _INTERFACE.search(t) for t in titles) or bool(
        _OPERATION.search(excerpt or '') or _output_change(excerpt or '') or
        (titles and _platform_api(titles[0], definition)))
