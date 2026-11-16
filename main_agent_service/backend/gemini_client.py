import os
import json
import re
import time
import asyncio
import subprocess
import urllib.parse
import xml.etree.ElementTree as ET
import httpx
from typing import Dict, Any, Optional, List, Tuple, Set
from dotenv import load_dotenv

load_dotenv()

DEFAULT_GCP_PROJECT = (
    os.getenv("GOOGLE_CLOUD_PROJECT")
    or os.getenv("FIRESTORE_PROJECT_ID")
    or "turing-outrider-509407-d7"
)

SUPPORTED_MODELS: List[Dict[str, str]] = [
    {
        "id": "gemini-4-hydrogen",
        "name": "Gemini 4 Hydrogen",
        "description": "최신 Gemini 4 고속/고정확도 모델. 빠른 응답과 높은 아키텍처·런북 추론 정확도 (기본 추천)",
        "badge": "Gemini 4 추천",
    },
    {
        "id": "gemini-4-argon",
        "name": "Gemini 4 Argon",
        "description": "최신 Gemini 4 심층 추론 모델. 복잡한 클라우드 인프라 아키텍처 및 작업계획서 정밀 검증",
        "badge": "Gemini 4 심층",
    },
    {
        "id": "gemini-4-carbon",
        "name": "Gemini 4 Carbon",
        "description": "최신 Gemini 4 대형 플래그십 모델. 트래픽 집중 시 429 한도 초과가 발생할 수 있음",
        "badge": "Gemini 4 플래그십",
    },
    {
        "id": "gemini-3.8-flash",
        "name": "Gemini 3.8 Flash",
        "description": "Gemini 3.8 플래그십 Flash 모델. 수요가 몰리면 503이 발생할 수 있음",
        "badge": "3.8 최신",
    },
    {
        "id": "gemini-3.5-flash-lite",
        "name": "Gemini 3.5 Flash Lite",
        "description": "경량 모델. 빠른 응답과 안정적인 검색 그라운딩",
        "badge": "안정",
    },
    {
        "id": "gemini-3.1-flash-lite",
        "name": "Gemini 3.1 Flash Lite",
        "description": "초경량/고속 모델. 가볍고 빠른 기술 질의응답에 최적화",
        "badge": "빠름",
    },
    {
        "id": "gemini-3.7-flash",
        "name": "Gemini 3.7 Flash",
        "description": "고성능 모델. 복잡한 아키텍처 및 런북 트레이드오프 분석",
        "badge": "고성능",
    },
    {
        "id": "gemini-3.6-flash",
        "name": "Gemini 3.6 Flash",
        "description": "안정적인 성능과 광범위한 웹 검색 그라운딩 지원",
        "badge": "안정",
    },
]

EXCLUDE_MODEL_TOKENS = (
    "tts",
    "image",
    "transcribe",
    "robotics",
    "computer-use",
    "embedding",
    "aqa",
    "nano-banana",
    "lyria",
    "veo",
    "imagen",
)


class GeminiClient:
    """
    AI Studio 및 Vertex AI (Agent Platform, locations/global) 엔드포인트를 모두 지원하는 Gemini 4 / 3 호출 클라이언트.
    mock-exam-app의 aiConfig.ts, AISettingsModal.tsx, aiFactCheckService.ts, server.js 아키텍처를 반영하여:
    1) Gemini 4 (gemini-4-hydrogen, gemini-4-argon, gemini-4-carbon) 지원
    2) Vertex AI / Agent Platform 호출 시 항상 locations/global 엔드포인트 라우팅 및 서버 ADC OAuth 토큰 / API Key 하이브리드 인증
    3) 모델별 thinkingConfig(thinkingLevel: 'low') 자동 설정 및 400/429/503 지수 백오프·자동 폴백
    4) API Key 종류 자동 감지(probe_key_kind) 및 모델 목록 동적 조회(fetch_model_catalog) 지원
    """

    _unsupported_thinking_models: Set[str] = set()
    _cached_adc_token: Optional[str] = None
    _cached_adc_expiry: float = 0.0

    @classmethod
    def _get_vertex_adc_token(cls) -> str:
        """
        Cloud Run 메타데이터 서버, 로컬 gcloud CLI, 또는 ADC(google.auth)에서
        Vertex AI 호출용 OAuth Bearer 토큰을 획득합니다.
        로컬 환경에서는 application_default_credentials.json의 권한/계정이 gcloud 활성 계정과 다를 수 있으므로
        Cloud Run 환경(K_SERVICE)에서는 메타데이터 서버를 우선하고, 로컬에서는 gcloud CLI를 우선합니다.
        """
        now = time.time()
        if cls._cached_adc_token and now < cls._cached_adc_expiry:
            return cls._cached_adc_token

        is_cloud_run = bool(os.getenv("K_SERVICE") or os.getenv("CLOUD_RUN_JOB"))

        # Cloud Run / GCE 환경: Metadata Server 우선
        if is_cloud_run:
            try:
                meta_url = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
                with httpx.Client(timeout=2.0) as client:
                    r = client.get(meta_url, headers={"Metadata-Flavor": "Google"})
                    if r.status_code == 200:
                        data = r.json()
                        token = (data.get("access_token") or "").strip()
                        if token:
                            cls._cached_adc_token = token
                            cls._cached_adc_expiry = now + float(data.get("expires_in", 1800)) - 120
                            return token
            except Exception:
                pass

        # 로컬 환경: 활성 gcloud 로그인 계정 토큰 우선
        if not is_cloud_run:
            try:
                cmd = "gcloud.cmd auth print-access-token" if os.name == "nt" else "gcloud auth print-access-token"
                out = subprocess.check_output(cmd, shell=True, text=True, stderr=subprocess.DEVNULL, timeout=12).strip()
                if out and not out.startswith("ERROR"):
                    cls._cached_adc_token = out
                    cls._cached_adc_expiry = now + 1500
                    return out
            except Exception:
                pass

        # 폴백: google.auth.default()
        try:
            import google.auth
            import google.auth.transport.requests
            creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
            creds.refresh(google.auth.transport.requests.Request())
            if creds.token:
                cls._cached_adc_token = creds.token.strip()
                cls._cached_adc_expiry = now + 1500
                return cls._cached_adc_token
        except Exception:
            pass

        return ""

    @classmethod
    def resolve_api_key(cls, api_key: Optional[str] = None) -> str:
        """
        브라우저 전달 API Key -> 환경변수(GEMINI_API_KEY 등) -> 서버 Vertex AI ADC 토큰(__VERTEX_ADC__) 순으로 조회합니다.
        """
        key = (api_key or "").strip()
        if key:
            return key
        for env_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "VERTEX_GEMINI_API_KEY", "VERTEX_API_KEY"):
            env_val = (os.getenv(env_name) or "").strip()
            if env_val:
                return env_val
        # 별도 키가 없더라도 서버 ADC 토큰이 있으면 Vertex AI global 엔드포인트(Gemini 4 등) 호출 가능
        if cls._get_vertex_adc_token():
            return "__VERTEX_ADC__"
        return ""

    @classmethod
    def get_thinking_config(cls, model: str) -> Dict[str, Any]:
        """
        모델 버전별로 알맞은 추론(Thinking) 최소화 옵션을 반환합니다 (mock-exam-app/aiFactCheckService.ts 동일).
        - Gemini 4.x / 3.x: thinkingLevel: 'low'
        - Gemini 2.5 Flash 계열: thinkingBudget: 0
        - Gemini 2.5 Pro 계열: thinkingBudget: 128
        """
        if model in cls._unsupported_thinking_models:
            return {}
        m = (model or "").lower().strip()
        if m.startswith("gemini-4") or m.startswith("gemini-3"):
            return {"thinkingConfig": {"thinkingLevel": "low"}}
        if m.startswith("gemini-2.5-flash"):
            return {"thinkingConfig": {"thinkingBudget": 0}}
        if m.startswith("gemini-2.5-pro"):
            return {"thinkingConfig": {"thinkingBudget": 128}}
        return {}

    @classmethod
    def build_call_params(
        cls,
        api_key: str,
        model: str,
        key_kind: str = "aistudio",
        project_id: str = "",
        prefer_adc_oauth: bool = False,
    ) -> Dict[str, Any]:
        """
        키 종류 및 모델에 맞는 generateContent 엔드포인트, 헤더, 요청 본문 형식을 반환합니다.
        - Agent Platform / Vertex AI (또는 gemini-4-* 글로벌 모델):
          Agent Platform API Key로 리전 없는 경로를 호출하면 asia-southeast1으로 라우팅되어
          global 전용 모델(gemini-4-hydrogen, gemini-4-argon, gemini-4-carbon)에서 404가 발생하므로
          항상 projects/{pid}/locations/global/publishers/google/models/{model}:generateContent 경로를 사용합니다.
        - AI Studio:
          https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}
        """
        key = (api_key or "").strip()
        model_id = (model or "gemini-4-hydrogen").strip()
        is_vertex_only_or_adc = (
            key == "__VERTEX_ADC__"
            or key_kind == "agentplatform"
            or key.startswith("AQ.")
            or (model_id.lower().startswith("gemini-4-") and not key.startswith("AIza"))
        )

        if is_vertex_only_or_adc:
            pid = (project_id or "").strip() or DEFAULT_GCP_PROJECT
            url = (
                f"https://aiplatform.googleapis.com/v1/projects/{urllib.parse.quote(pid)}"
                f"/locations/global/publishers/google/models/{urllib.parse.quote(model_id)}:generateContent"
            )
            headers: Dict[str, str] = {"Content-Type": "application/json"}
            adc_token = cls._get_vertex_adc_token() if (prefer_adc_oauth or key == "__VERTEX_ADC__" or not key) else ""
            if adc_token:
                headers["Authorization"] = f"Bearer {adc_token}"
            elif key and key != "__VERTEX_ADC__":
                headers["x-goog-api-key"] = key
            else:
                fallback_token = cls._get_vertex_adc_token()
                if fallback_token:
                    headers["Authorization"] = f"Bearer {fallback_token}"
            return {
                "url": url,
                "headers": headers,
                "needs_role": True,
                "is_vertex": True,
                "project_id": pid,
            }
        else:
            return {
                "url": f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(model_id)}:generateContent?key={key}",
                "headers": {"Content-Type": "application/json"},
                "needs_role": False,
                "is_vertex": False,
                "project_id": "",
            }

    @classmethod
    async def probe_key_kind(cls, api_key: str, project_id: str = "") -> Optional[str]:
        """
        입력된 API Key가 AI Studio('aistudio')에서 동작하는지, Agent Platform('agentplatform')에서 동작하는지
        실제 경량 호출로 확인합니다 (mock-exam-app/aiConfig.ts probeKeyKind 이식).
        """
        key = (api_key or "").strip()
        if not key or key == "__VERTEX_ADC__":
            return None

        async def _probe(kind: str) -> bool:
            try:
                pid = (project_id or "").strip() or DEFAULT_GCP_PROJECT
                if kind == "agentplatform":
                    url = (
                        f"https://aiplatform.googleapis.com/v1/projects/{urllib.parse.quote(pid)}"
                        f"/locations/global/publishers/google/models/gemini-4-hydrogen:generateContent"
                    )
                    headers = {"Content-Type": "application/json", "x-goog-api-key": key}
                    body = {
                        "contents": [{"role": "user", "parts": [{"text": "hi"}]}],
                        "generationConfig": {"maxOutputTokens": 5, "thinkingConfig": {"thinkingLevel": "low"}},
                    }
                else:
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={key}"
                    headers = {"Content-Type": "application/json"}
                    body = {
                        "contents": [{"parts": [{"text": "hi"}]}],
                        "generationConfig": {"maxOutputTokens": 5},
                    }
                async with httpx.AsyncClient(timeout=8.0) as client:
                    res = await client.post(url, headers=headers, json=body)
                    return res.status_code == 200
            except Exception:
                return False

        if await _probe("aistudio"):
            return "aistudio"
        if await _probe("agentplatform"):
            return "agentplatform"
        return None

    @classmethod
    async def fetch_model_catalog(cls, api_key: str = "", key_kind: str = "aistudio") -> List[Dict[str, str]]:
        """
        Gemini ListModels API로 사용 가능한 모델 목록을 조회하고 상단에 Gemini 4 모델(hydrogen, argon, carbon)을 병합합니다.
        Agent Platform 키이거나 키가 없을 때는 SUPPORTED_MODELS 기본 카탈로그를 반환합니다.
        """
        key = (api_key or "").strip()
        if not key or key == "__VERTEX_ADC__" or key_kind == "agentplatform":
            return list(SUPPORTED_MODELS)

        url = f"https://generativelanguage.googleapis.com/v1beta/models?key={key}&pageSize=200"
        async with httpx.AsyncClient(timeout=10.0) as client:
            res = await client.get(url)
            if res.status_code != 200:
                try:
                    detail = res.json().get("error", {}).get("message")
                except Exception:
                    detail = f"HTTP {res.status_code}"
                raise ValueError(detail or f"모델 목록 조회 실패 ({res.status_code})")
            data = res.json()

        def _to_badge(short_id: str) -> str:
            if short_id.startswith("gemini-4"):
                return "Gemini 4"
            if "preview" in short_id:
                return "프리뷰"
            if "lite" in short_id:
                return "경량"
            if "pro" in short_id:
                return "고성능"
            return "Flash"

        def _ver_num(short_id: str) -> float:
            m = re.search(r"gemini-(\d+(?:\.\d+)?)", short_id)
            return float(m.group(1)) if m else 0.0

        fetched: List[Dict[str, str]] = []
        for m in data.get("models", []):
            methods = m.get("supportedGenerationMethods") or []
            if "generateContent" not in methods:
                continue
            short_id = str(m.get("name") or "").replace("models/", "")
            if not short_id.startswith("gemini"):
                continue
            if any(tok in short_id for tok in EXCLUDE_MODEL_TOKENS):
                continue
            in_k = round((m.get("inputTokenLimit") or 0) / 1000)
            out_k = round((m.get("outputTokenLimit") or 0) / 1000)
            fetched.append({
                "id": short_id,
                "name": m.get("displayName") or short_id,
                "description": f"입력 {in_k}K · 출력 {out_k}K 토큰",
                "badge": _to_badge(short_id),
            })

        fetched.sort(key=lambda x: (-_ver_num(x["id"]), x["id"]))
        existing_ids = {m["id"] for m in fetched}
        gemini4_top = [m for m in SUPPORTED_MODELS if m["id"].startswith("gemini-4-") and m["id"] not in existing_ids]
        return gemini4_top + fetched if fetched else list(SUPPORTED_MODELS)

    @staticmethod
    def _unescape_json_value(val: Any) -> Any:
        """LLM이 JSON 문자열 내부에 이중 이스케이프(\\n, \\r\\n, \\t)한 개행 문자를 실제 줄바꿈(\n)으로 정규화합니다."""
        if isinstance(val, str):
            text = val.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\r", "\n").replace("\\t", "    ")
            return text.replace("\r\n", "\n").replace("\r", "\n")
        if isinstance(val, list):
            if all(isinstance(x, (str, int, float)) for x in val):
                joined = "\n".join(str(x) for x in val if str(x).strip())
                return GeminiClient._unescape_json_value(joined)
            return [GeminiClient._unescape_json_value(x) for x in val]
        if isinstance(val, dict):
            return {k: GeminiClient._unescape_json_value(v) for k, v in val.items()}
        return val

    @staticmethod
    def extract_json_dict(raw_text: str) -> Dict[str, Any]:
        """LLM 응답 문자열에서 코드펜스나 부가 설명을 제거하고 JSON 객체를 안전하게 파싱합니다."""
        cleaned = re.sub(r'^```(?:json)?\s*|\s*```$', '', (raw_text or "").strip(), flags=re.IGNORECASE)
        cleaned_repaired = re.sub(r',\s*([}\]])', r'\1', cleaned)
        for candidate in (cleaned, cleaned_repaired):
            try:
                parsed = json.loads(candidate)
                if isinstance(parsed, dict):
                    return GeminiClient._unescape_json_value(parsed)
            except json.JSONDecodeError:
                pass

        match = re.search(r'\{[\s\S]*\}', cleaned)
        if match:
            raw_obj = match.group(0)
            for candidate in (raw_obj, re.sub(r',\s*([}\]])', r'\1', raw_obj)):
                try:
                    parsed = json.loads(candidate)
                    if isinstance(parsed, dict):
                        return GeminiClient._unescape_json_value(parsed)
                except json.JSONDecodeError:
                    pass
        raise ValueError("응답에서 유효한 JSON 객체를 찾을 수 없습니다.")

    @classmethod
    async def generate_content(
        cls,
        prompt: str,
        api_key: str,
        model: str = "gemini-4-hydrogen",
        key_kind: str = "agentplatform",
        project_id: str = "",
        system_instruction: Optional[str] = None,
        temperature: float = 0.2,
        response_mime_type: Optional[str] = None,
        use_google_search: bool = False,
    ) -> str:
        """Gemini 모델을 호출하여 응답 텍스트를 반환합니다."""
        text, _ = await cls.generate_content_with_sources(
            prompt=prompt,
            api_key=api_key,
            model=model,
            key_kind=key_kind,
            project_id=project_id,
            system_instruction=system_instruction,
            temperature=temperature,
            response_mime_type=response_mime_type,
            use_google_search=use_google_search,
        )
        return text

    @classmethod
    async def _post_generate_with_retry(
        cls,
        client: httpx.AsyncClient,
        url: str,
        headers: Dict[str, str],
        contents: List[Dict[str, Any]],
        model: str,
        temperature: float,
        response_mime_type: Optional[str],
        system_instruction: Optional[str],
        use_google_search: bool,
    ) -> httpx.Response:
        """
        mock-exam-app의 callGenerateContent 로직과 동일하게:
        - thinkingConfig / responseMimeType / google_search 미지원(400) 시 해당 옵션을 제거하고 즉시 재시도
        - 429(Rate Limit) / 503(Overloaded) 발생 시 짧은 백오프 후 재시도
        """
        allow_thinking = model not in cls._unsupported_thinking_models
        allow_json_mime = bool(response_mime_type) and not use_google_search
        allow_search = bool(use_google_search) and not response_mime_type
        backoff_delays = [1.5]

        def _build_body() -> Dict[str, Any]:
            gen_cfg: Dict[str, Any] = {
                "temperature": temperature,
                "maxOutputTokens": 4096,
            }
            if allow_thinking:
                gen_cfg.update(cls.get_thinking_config(model))
            if allow_json_mime and response_mime_type:
                gen_cfg["responseMimeType"] = response_mime_type
            payload: Dict[str, Any] = {
                "contents": contents,
                "generationConfig": gen_cfg,
            }
            if system_instruction:
                payload["systemInstruction"] = {"parts": [{"text": system_instruction}]}
            if allow_search:
                payload["tools"] = [{"google_search": {}}]
            return payload

        attempt = 0
        resp: Optional[httpx.Response] = None
        while attempt <= len(backoff_delays):
            resp = await client.post(url, headers=headers, json=_build_body())
            if resp.status_code == 200:
                return resp

            err_msg = resp.text[:400]
            if resp.status_code == 400:
                if allow_thinking and re.search(r"thinking", err_msg, re.IGNORECASE):
                    cls._unsupported_thinking_models.add(model)
                    allow_thinking = False
                    continue
                if allow_search:
                    allow_search = False
                    continue
                if allow_json_mime and re.search(r"mime|response_mime_type|responseMimeType", err_msg, re.IGNORECASE):
                    allow_json_mime = False
                    continue
                break

            if resp.status_code in (429, 503) and attempt < len(backoff_delays):
                await asyncio.sleep(backoff_delays[attempt])
                attempt += 1
                continue

            break

        return resp  # type: ignore

    @classmethod
    async def generate_content_with_sources(
        cls,
        prompt: str,
        api_key: str,
        model: str = "gemini-4-hydrogen",
        key_kind: str = "agentplatform",
        project_id: str = "",
        system_instruction: Optional[str] = None,
        temperature: float = 0.2,
        response_mime_type: Optional[str] = None,
        use_google_search: bool = False,
    ) -> Tuple[str, List[Dict[str, str]]]:
        """
        Gemini 4 / 3 모델을 호출하여 (응답 텍스트, Google 검색 출처 리스트) 튜플을 반환합니다.
        - mock-exam-app의 server.js(/api/vertex-generate/:model) 방식과 동일하게,
          Vertex AI / Agent Platform 호출 시 locations/global 엔드포인트를 사용하며
          전달된 API Key 실패(401/403/404) 시 서버 ADC OAuth 토큰으로 자동 폴백하고,
          모델 한도 초과(429) 또는 미지원(404) 시 gemini-4-hydrogen -> gemini-3.8-flash -> gemini-2.5-flash 순으로 안전하게 폴백합니다.
        """
        effective_key = cls.resolve_api_key(api_key)
        if not effective_key:
            raise ValueError("Gemini API Key 또는 서버 Vertex AI 인증이 설정되지 않았습니다.")

        target_model = (model or "gemini-4-hydrogen").strip()
        call_params = cls.build_call_params(effective_key, target_model, key_kind, project_id)
        url = call_params["url"]
        headers = call_params["headers"]
        needs_role = call_params["needs_role"]

        def _make_contents(with_role: bool) -> List[Dict[str, Any]]:
            if with_role:
                return [{"role": "user", "parts": [{"text": prompt}]}]
            return [{"parts": [{"text": prompt}]}]

        async with httpx.AsyncClient(timeout=40.0) as client:
            resp = await cls._post_generate_with_retry(
                client=client,
                url=url,
                headers=headers,
                contents=_make_contents(needs_role),
                model=target_model,
                temperature=temperature,
                response_mime_type=response_mime_type,
                system_instruction=system_instruction,
                use_google_search=use_google_search,
            )

            # 1차 폴백: API Key 호출이 401/403/404로 실패했거나 AI Studio에서 Gemini 4를 호출해 404가 난 경우,
            # 서버 ADC OAuth Bearer 토큰 + locations/global 경로로 동일 모델(예: gemini-4-hydrogen) 즉시 재시도
            if resp.status_code in (401, 403, 404) and cls._get_vertex_adc_token():
                adc_params = cls.build_call_params(
                    "__VERTEX_ADC__", target_model, "agentplatform", project_id, prefer_adc_oauth=True
                )
                if adc_params["url"] != url or adc_params["headers"] != headers:
                    resp = await cls._post_generate_with_retry(
                        client=client,
                        url=adc_params["url"],
                        headers=adc_params["headers"],
                        contents=_make_contents(True),
                        model=target_model,
                        temperature=temperature,
                        response_mime_type=response_mime_type,
                        system_instruction=system_instruction,
                        use_google_search=use_google_search,
                    )

            # 2차 폴백: 요청한 모델(예: gemini-4-carbon 429 한도 초과 등)이 실패한 경우
            # gemini-4-hydrogen -> gemini-4-argon -> gemini-2.5-flash 순으로 폴백
            if resp.status_code in (404, 400, 403, 429, 503):
                fallback_models = [
                    m for m in ("gemini-4-hydrogen", "gemini-4-argon", "gemini-2.5-flash", "gemini-2.0-flash")
                    if m != target_model
                ]
                for fb_model in fallback_models:
                    fb_params = cls.build_call_params(
                        effective_key,
                        fb_model,
                        "agentplatform" if fb_model.startswith("gemini-4-") else key_kind,
                        project_id,
                        prefer_adc_oauth=fb_model.startswith("gemini-4-"),
                    )
                    resp = await cls._post_generate_with_retry(
                        client=client,
                        url=fb_params["url"],
                        headers=fb_params["headers"],
                        contents=_make_contents(fb_params["needs_role"]),
                        model=fb_model,
                        temperature=temperature,
                        response_mime_type=response_mime_type,
                        system_instruction=system_instruction,
                        use_google_search=False,
                    )
                    if resp.status_code == 200:
                        break

            if resp.status_code != 200:
                err_text = resp.text[:300]
                raise RuntimeError(f"Gemini API 호출 실패 ({resp.status_code}): {err_text}")

            data = resp.json()
            try:
                candidates = data.get("candidates", [])
                if not candidates:
                    return "", []

                cand = candidates[0]
                parts = cand.get("content", {}).get("parts", [])
                # Thought 파트(thought: True)는 제외하고 실제 응답 텍스트만 추출
                text_chunks = [
                    p.get("text", "")
                    for p in parts
                    if p.get("text") and not p.get("thought")
                ]
                if not text_chunks:
                    text_chunks = [p.get("text", "") for p in parts if p.get("text")]
                full_text = "\n".join(text_chunks).strip()

                web_sources: List[Dict[str, str]] = []
                grounding_meta = cand.get("groundingMetadata") or {}
                for chunk in grounding_meta.get("groundingChunks", []):
                    web_info = chunk.get("web") or {}
                    uri = web_info.get("uri")
                    title = web_info.get("title") or uri
                    if uri and not any(s["url"] == uri for s in web_sources):
                        web_sources.append({"title": f"🌐 [Google 검색] {title}", "url": uri, "project": "Google Web"})

                return full_text, web_sources[:5]
            except Exception as e:
                raise RuntimeError(f"Gemini 응답 파싱 실패: {e}")

    @staticmethod
    async def search_google_web_snippets(query: str, max_results: int = 4) -> List[Dict[str, str]]:
        """
        사내 데이터(Outline/Firestore)에 결과가 없거나 외부 제품/기술 검색이 필요할 때
        공개 웹 검색 결과를 보조 컨텍스트로 가져옵니다.
        """
        results: List[Dict[str, str]] = []
        encoded_q = urllib.parse.quote(query)
        rss_url = f"https://news.google.com/rss/search?q={encoded_q}&hl=ko&gl=KR&ceid=KR:ko"
        try:
            async with httpx.AsyncClient(timeout=6.0, follow_redirects=True) as client:
                resp = await client.get(rss_url)
                if resp.status_code == 200 and resp.text:
                    root = ET.fromstring(resp.text)
                    for item in root.findall(".//item")[:max_results]:
                        title = (item.findtext("title") or "").strip()
                        link = (item.findtext("link") or "").strip()
                        pub_date = (item.findtext("pubDate") or "")[:16].strip()
                        if title and link:
                            results.append({
                                "title": f"🌐 {title}",
                                "url": link,
                                "date": pub_date,
                                "project": "Google 검색"
                            })
        except Exception:
            pass
        return results
