import os
import json
import re
import urllib.parse
import xml.etree.ElementTree as ET
import httpx
from typing import Dict, Any, Optional, List, Tuple
from dotenv import load_dotenv

load_dotenv()


class GeminiClient:
    """
    AI Studio 및 Vertex AI (Agent Platform) 엔드포인트를 모두 지원하는 Gemini 호출 클라이언트.
    Google Search Grounding(웹 검색 연동) 및 JSON 응답 파싱 기능을 포함합니다.
    """
    @staticmethod
    def resolve_api_key(api_key: Optional[str] = None) -> str:
        """브라우저 전달 API Key가 비어 있을 경우 환경변수(GEMINI_API_KEY 등)에서 폴백 키를 조회합니다."""
        key = (api_key or "").strip()
        if key:
            return key
        for env_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "VERTEX_GEMINI_API_KEY"):
            env_val = (os.getenv(env_name) or "").strip()
            if env_val:
                return env_val
        return ""

    @staticmethod
    def build_call_params(
        api_key: str,
        model: str,
        key_kind: str = "aistudio",
        project_id: str = ""
    ) -> Dict[str, Any]:
        key = api_key.strip()
        model_id = model.strip()

        if key_kind == "agentplatform" or key.startswith("AQ."):
            pid = project_id.strip()
            path = (
                f"projects/{pid}/locations/global/publishers/google/models/{model_id}"
                if pid
                else f"publishers/google/models/{model_id}"
            )
            return {
                "url": f"https://aiplatform.googleapis.com/v1/{path}:generateContent",
                "headers": {
                    "Content-Type": "application/json",
                    "x-goog-api-key": key
                },
                "needs_role": True
            }
        else:
            return {
                "url": f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent?key={key}",
                "headers": {
                    "Content-Type": "application/json"
                },
                "needs_role": False
            }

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
        cleaned = re.sub(r'^```(?:json)?\s*|\s*```$', '', raw_text.strip(), flags=re.IGNORECASE)
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, dict):
                return GeminiClient._unescape_json_value(parsed)
        except json.JSONDecodeError:
            pass

        match = re.search(r'\{[\s\S]*\}', cleaned)
        if match:
            parsed = json.loads(match.group(0))
            if isinstance(parsed, dict):
                return GeminiClient._unescape_json_value(parsed)
        raise ValueError("응답에서 유효한 JSON 객체를 찾을 수 없습니다.")

    @classmethod
    async def generate_content(
        cls,
        prompt: str,
        api_key: str,
        model: str = "gemini-3.5-flash-lite",
        key_kind: str = "aistudio",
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
    async def generate_content_with_sources(
        cls,
        prompt: str,
        api_key: str,
        model: str = "gemini-3.5-flash-lite",
        key_kind: str = "aistudio",
        project_id: str = "",
        system_instruction: Optional[str] = None,
        temperature: float = 0.2,
        response_mime_type: Optional[str] = None,
        use_google_search: bool = False,
    ) -> Tuple[str, List[Dict[str, str]]]:
        """
        Gemini 모델을 호출하여 (응답 텍스트, Google 검색 출처 리스트) 튜플을 반환합니다.
        use_google_search=True 인 경우 Gemini의 Google Search Grounding 도구를 활성화하며,
        모델이 해당 도구를 지원하지 않을 경우 자동으로 일반 생성으로 폴백합니다.
        """
        effective_key = cls.resolve_api_key(api_key)
        if not effective_key:
            raise ValueError("Gemini API Key가 제공되지 않았습니다.")

        call_params = cls.build_call_params(effective_key, model, key_kind, project_id)
        url = call_params["url"]
        headers = call_params["headers"]
        needs_role = call_params["needs_role"]

        contents = []
        if needs_role:
            contents.append({"role": "user", "parts": [{"text": prompt}]})
        else:
            contents.append({"parts": [{"text": prompt}]})

        gen_config: Dict[str, Any] = {
            "temperature": temperature,
            "maxOutputTokens": 4096
        }
        if response_mime_type:
            gen_config["responseMimeType"] = response_mime_type

        body: Dict[str, Any] = {
            "contents": contents,
            "generationConfig": gen_config
        }

        if system_instruction:
            body["systemInstruction"] = {
                "parts": [{"text": system_instruction}]
            }

        if use_google_search and not response_mime_type:
            body["tools"] = [{"google_search": {}}]

        async with httpx.AsyncClient(timeout=35.0) as client:
            resp = await client.post(url, headers=headers, json=body)
            # 만약 선택된 모델이 google_search tool 파라미터를 지원하지 않아 400이 반환되면 tools 없이 즉시 재시도
            if resp.status_code == 400 and "tools" in body:
                body.pop("tools", None)
                resp = await client.post(url, headers=headers, json=body)

            # 요청한 모델 ID(예: gemini-3.5-flash-lite) 또는 project_id 경로가 맞지 않을 경우(404/400/403) 표준 Flash 모델 및 글로벌 경로로 자동 폴백
            if resp.status_code in (404, 400, 403):
                for fb_pid in ([project_id, ""] if project_id else [""]):
                    for fb_model in ("gemini-2.5-flash", "gemini-2.0-flash"):
                        fb_params = cls.build_call_params(effective_key, fb_model, key_kind, fb_pid)
                        if fb_params["url"] == url:
                            continue
                        body.pop("tools", None)
                        resp = await client.post(fb_params["url"], headers=fb_params["headers"], json=body)
                        if resp.status_code == 200:
                            break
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
