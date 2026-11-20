import os
import re
import time
import math
import logging
import asyncio
import subprocess
from typing import Dict, Any, List, Optional
import httpx
from dotenv import load_dotenv
from .outline_client import detect_project_scope, detect_all_project_scopes, extract_search_keywords, SEARCH_STOP_WORDS

load_dotenv()

logger = logging.getLogger(__name__)

try:
    import google.auth
    from google.auth.transport.requests import Request as GoogleAuthRequest
    from google.cloud import firestore
    from google.cloud.firestore_v1.vector import Vector
    from google.cloud.firestore_v1.base_vector_query import DistanceMeasure
    from google.cloud.firestore_v1.base_query import FieldFilter
    from google.oauth2.credentials import Credentials
    FIRESTORE_AVAILABLE = True
except ImportError:
    FIRESTORE_AVAILABLE = False


# 과제별 핵심 운영/질의응답 슬랙 채널 매핑 (Firestore slack_embeddings 컬렉션 기준)
PROJECT_OPS_CHANNELS: Dict[str, List[str]] = {
    "DQA": [
        "cloit-in-dqa",
        "dqa_bespin_ops",
        "dqa-정규잡-운영",
        "dqa-ingest-ops",
        "dqa-mits",
        "cloit-in-dqa-monitor",
    ],
    "SCOUTER": [
        "dhs-op",
        "dhs-jira-noti",
        "scouter-service-alert",
        "cloit-in-devops",
        "cloit-in-all",
    ],
    "DHS": [
        "dhs-op",
        "dhs-jira-noti",
        "dhs-data-ops",
        "scouter-service-alert",
        "cloit-in-devops",
    ],
    "BDA": [
        "cloit-in-sa",
        "cloit-in-devops",
        "sadmin",
        "sa-ops",
        "sa-service-ops",
        "cloit-in-bda-ta",
    ],
}

DEFAULT_COMMON_CHANNELS: List[str] = [
    "cloit-in-dqa",
    "dqa_bespin_ops",
    "dhs-op",
    "cloit-in-sa",
    "cloit-in-devops",
    "sadmin",
    "sa-ops",
]


def infer_project_from_channel(channel: str) -> str:
    ch = (channel or "").lower()
    if "dqa" in ch:
        return "DQA"
    if "scouter" in ch or "dhs" in ch:
        return "SCOUTER"
    return "BDA"


class FirestoreClient:
    """
    Google Cloud Firestore (`turing-outrider-509407-d7` / `slack_embeddings` 컬렉션 52,700+건)에서
    768차원 Vertex AI 벡터 검색(find_nearest) 및 과제별 운영 채널 하이브리드 검색을 수행하여
    질의응답 및 작업계획서 생성을 위한 실무 컨텍스트를 제공합니다.
    """

    def __init__(self):
        self.project_id = os.getenv("FIRESTORE_PROJECT_ID", "turing-outrider-509407-d7").strip()
        self.collection_name = os.getenv("FIRESTORE_COLLECTION", "slack_embeddings").strip()
        self.embedding_model = os.getenv("FIRESTORE_EMBEDDING_MODEL", "text-embedding-004").strip()
        self.vertex_api_key = (
            os.getenv("VERTEX_GEMINI_API_KEY")
            or os.getenv("GOOGLE_API_KEY")
            or os.getenv("GOOGLE_CLOUD_API_KEY")
            or ""
        ).strip()

        self._db: Optional[ Any ] = None
        self._token_value: Optional[str] = None
        self._token_expires_at: float = 0.0

        # 벡터 인덱스 상태 캐시 (인덱스 빌드 중일 때 불필요한 지연 방지, 60초마다 자동 재시도)
        self._vector_index_backoff_until: float = 0.0

        # 채널별 경량 문서 인메모리 캐시: {channel_name: (fetched_at, [docs])}
        self._channel_cache: Dict[str, tuple[float, List[Dict[str, Any]]]] = {}
        self._cache_ttl_sec: float = 600.0  # 10분

    def _get_gcloud_token(self) -> Optional[str]:
        now = time.time()
        if self._token_value and now < self._token_expires_at:
            return self._token_value

        # 1. Cloud Run (K_SERVICE) 또는 서비스 계정 ADC 환경에서는 google.auth.default()로 자동 갱신 토큰 획득
        if os.getenv("K_SERVICE") or os.getenv("GOOGLE_APPLICATION_CREDENTIALS"):
            try:
                creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
                if not creds.valid:
                    creds.refresh(GoogleAuthRequest())
                if creds.token:
                    self._token_value = creds.token
                    self._token_expires_at = now + 2400.0
                    return creds.token
            except Exception as e:
                logger.debug("ADC 토큰 갱신 실패: %s", e)
            if os.getenv("K_SERVICE"):
                return None

        # 2. 로컬 개발 환경에서는 gcloud CLI 토큰 활용
        try:
            cmd = "gcloud.cmd" if os.name == "nt" else "gcloud"
            token = subprocess.check_output(
                [cmd, "auth", "print-access-token"],
                text=True,
                timeout=8,
                stderr=subprocess.DEVNULL
            ).strip()
            if token:
                self._token_value = token
                self._token_expires_at = now + 2400.0  # 40분 캐싱
                return token
        except Exception as e:
            logger.debug("gcloud 토큰 조회 실패 (기본 ADC 사용): %s", e)
        return None

    def _get_db(self):
        if not FIRESTORE_AVAILABLE:
            return None

        # Cloud Run 환경에서는 서비스 계정 ADC가 자동 연결 및 갱신되므로 단일 인스턴스 재사용
        if os.getenv("K_SERVICE"):
            if self._db is not None:
                return self._db
            try:
                self._db = firestore.Client(project=self.project_id)
                return self._db
            except Exception as e:
                logger.warning("Cloud Run Firestore ADC 초기화 실패: %s", e)
                return None

        now = time.time()
        if self._db is not None and now < self._token_expires_at:
            return self._db

        token = self._get_gcloud_token()
        try:
            if token:
                creds = Credentials(token)
                self._db = firestore.Client(project=self.project_id, credentials=creds)
            else:
                self._db = firestore.Client(project=self.project_id)
            return self._db
        except Exception as e:
            logger.warning("Firestore 클라이언트 초기화 실패: %s", e)
            return None

    async def get_query_embedding(self, text: str) -> Optional[List[float]]:
        """Vertex AI text-embedding-004 (768차원) 임베딩 벡터를 생성합니다."""
        clean_text = (text or "").strip()[:1200]
        if not clean_text:
            return None

        base_endpoint = (
            f"https://aiplatform.googleapis.com/v1/projects/{self.project_id}"
            f"/locations/global/publishers/google/models/{self.embedding_model}:predict"
        )
        url = f"{base_endpoint}?key={self.vertex_api_key}" if self.vertex_api_key else base_endpoint
        payload = {"instances": [{"content": clean_text}]}
        headers: Dict[str, str] = {"Content-Type": "application/json"}
        if not self.vertex_api_key:
            token = self._get_gcloud_token()
            if token:
                headers["Authorization"] = f"Bearer {token}"

        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.post(url, json=payload, headers=headers)
                if resp.status_code != 200 and self.vertex_api_key:
                    # API 키 실패 시 Cloud Run/로컬 ADC Bearer 토큰으로 2차 시도
                    token = self._get_gcloud_token()
                    if token:
                        resp = await client.post(
                            base_endpoint,
                            json=payload,
                            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"}
                        )
                if resp.status_code == 200:
                    preds = resp.json().get("predictions", [])
                    if preds:
                        vec = preds[0].get("embeddings", {}).get("values", [])
                        if len(vec) == 768:
                            return vec
        except Exception as e:
            logger.debug("Vertex AI 질의 임베딩 생성 실패: %s", e)
        return None

    def _fetch_channels_sync(self, channels: List[str]) -> List[Dict[str, Any]]:
        """지정된 운영 슬랙 채널들의 문서를 Firestore에서 조회(10분 캐싱)합니다."""
        db = self._get_db()
        if not db:
            return []

        now = time.time()
        results: List[Dict[str, Any]] = []
        missing_channels: List[str] = []

        for ch in channels:
            cached = self._channel_cache.get(ch)
            if cached and (now - cached[0]) < self._cache_ttl_sec:
                results.extend(cached[1])
            else:
                missing_channels.append(ch)

        if missing_channels:
            col = db.collection(self.collection_name)
            # Firestore 'in' 필터는 최대 10개까지 지원하므로 10개씩 분할 조회
            for i in range(0, len(missing_channels), 10):
                batch_channels = missing_channels[i:i + 10]
                try:
                    query_ref = col.where(
                        filter=FieldFilter("channel", "in", batch_channels)
                    ).select(
                        ["channel", "author", "created_at", "summary", "text", "reply_count", "thread_ts"]
                    )
                    grouped: Dict[str, List[Dict[str, Any]]] = {ch: [] for ch in batch_channels}
                    for doc in query_ref.stream():
                        d = doc.to_dict()
                        d["id"] = doc.id
                        ch_name = d.get("channel", "")
                        if ch_name in grouped:
                            grouped[ch_name].append(d)

                    for ch_name, ch_docs in grouped.items():
                        self._channel_cache[ch_name] = (now, ch_docs)
                        results.extend(ch_docs)
                except Exception as e:
                    logger.warning("Firestore 채널(%s) 조회 오류: %s", batch_channels, e)

        return results

    def _vector_search_sync(
        self,
        query_vector: List[float],
        limit: int = 15,
    ) -> List[Dict[str, Any]]:
        """Firestore Native Vector Search (find_nearest)를 실행합니다."""
        if time.time() < self._vector_index_backoff_until:
            return []

        db = self._get_db()
        if not db:
            return []

        try:
            col = db.collection(self.collection_name)
            vq = col.find_nearest(
                vector_field="embedding",
                query_vector=Vector(query_vector),
                limit=limit,
                distance_measure=DistanceMeasure.COSINE,
            )
            docs = vq.get(retry=None)
            items: List[Dict[str, Any]] = []
            for rank, doc in enumerate(docs):
                d = doc.to_dict()
                d["id"] = doc.id
                d.pop("embedding", None)
                d["_vector_rank"] = rank
                items.append(d)
            return items
        except Exception as e:
            err_str = str(e)
            if any(m in err_str for m in ("Missing vector index", "FAILED_PRECONDITION", "currently building", "requires an index")):
                logger.info("Firestore 벡터 인덱스 준비 중 (60초간 채널 하이브리드 검색으로 자동 전환)")
                self._vector_index_backoff_until = time.time() + 60.0
            else:
                logger.warning("Firestore 벡터 검색 실패: %s", e)
            return []

    @staticmethod
    def clean_slack_text(text: str) -> str:
        """슬랙 원문 내 <@U...>, <mailto:a|b>, <http...|label> 마크업을 읽기 쉽게 정리합니다."""
        if not text:
            return ""
        cleaned = re.sub(r'<mailto:[^|>]+?\|([^>]+)>', r'\1', text)
        cleaned = re.sub(r'<(https?://[^|>]+)\|([^>]+)>', r'\2 (\1)', cleaned)
        cleaned = re.sub(r'<(https?://[^>]+)>', r'\1', cleaned)
        cleaned = re.sub(r'<@[A-Z0-9]+>', '@담당자', cleaned)
        return cleaned.strip()

    @staticmethod
    def extract_thread_excerpt(cleaned_text: str, keywords: List[str], max_len: int = 1200) -> str:
        """
        긴 슬랙 스레드 본문(댓글 수십 개) 중에서 사용자 질문의 핵심 키워드(예: play.google.com, 401, dns 등)가
        실제 언급되고 해결책이 논의된 댓글 구간을 추출합니다.
        """
        if not cleaned_text:
            return ""
        if "--- 스레드 댓글" not in cleaned_text:
            return cleaned_text[:max_len]

        parts = cleaned_text.split("--- 스레드 댓글", 1)
        header_part = parts[0].strip()
        replies_part = parts[1]

        # 댓글 블록('• [YYYY-MM-DD ...]: ...') 단위로 분리
        reply_blocks = re.split(r'(?=• \[\d{4}-\d{2}-\d{2})', replies_part)
        reply_blocks = [b.strip() for b in reply_blocks if b.strip().startswith("• [")]
        if not reply_blocks:
            return cleaned_text[:max_len]

        # 도메인이나 구체적인 기술/솔루션 키워드(예: brotli, nodejs, play.google.com 등)를 일반 수식어('취약점', '조치', '점검')보다 최우선 탐색
        generic_kws = {
            "cloud", "run", "google", "com", "연결", "안되는데", "작업", "권한", "요청", "설정", "확인",
            "취약점", "보안취약점", "보안", "조치", "점검", "패치", "대응", "방법", "가이드", "업데이트",
        }
        specific_kws = [k for k in keywords if k not in generic_kws]
        target_kws = specific_kws if specific_kws else keywords

        best_idx = -1
        best_hits = 0
        for idx, block in enumerate(reply_blocks):
            b_lower = block.lower()
            hits = sum((4 if (k in specific_kws and re.search(r'[a-z0-9]', k)) else (2 if "." in k else 1)) for k in target_kws if k in b_lower)
            if hits > best_hits:
                best_hits = hits
                best_idx = idx

        if best_idx == -1:
            return header_part[:350] + "\n" + "\n".join(reply_blocks[:3])[:max_len - 350]

        # 매칭된 댓글부터 후속 답변(해결책 포함) 최대 4개 댓글 블록 결합
        selected_blocks = reply_blocks[best_idx: best_idx + 4]
        excerpt = "\n".join(selected_blocks)
        if len(excerpt) > max_len:
            excerpt = excerpt[:max_len] + "..."
        return excerpt

    async def search_context(
        self,
        query: str,
        project_scope: Optional[str] = None,
        limit: int = 4,
        semantic_keywords: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        사용자 질문 또는 작업계획서 요청에 대해 Firestore(`slack_embeddings`)에서
        가장 연관도 높은 사내 슬랙 스레드/운영 이력을 검색하여 반환합니다.
        """
        mentioned_projects = detect_all_project_scopes(query or "")
        scoped_project = project_scope or (mentioned_projects[0] if mentioned_projects else None)
        target_projects: List[str] = []
        if scoped_project:
            target_projects.append(scoped_project)
        for p in mentioned_projects:
            if p not in target_projects:
                target_projects.append(p)

        target_channels: List[str] = []
        for tp in target_projects:
            for ch in PROJECT_OPS_CHANNELS.get(tp, []):
                if ch not in target_channels:
                    target_channels.append(ch)
        if not target_channels:
            target_channels = list(DEFAULT_COMMON_CHANNELS)

        # 알람/장애/메모리/OOM 관련 키워드가 있으면 알람 채널도 후보에 추가
        q_lower = (query or "").lower()
        sem_joined = " ".join(str(x).lower() for x in (semantic_keywords or []))
        combined_q_lower = f"{q_lower} {sem_joined}"

        if "DQA" in target_projects and any(k in combined_q_lower for k in ["알람", "장애", "에러", "oom", "메모리", "실패", "alert"]):
            for ach in ("dqa-gcp-alarm", "dqa-profile-alarm"):
                if ach not in target_channels:
                    target_channels.append(ach)
        if any(k in combined_q_lower for k in ["grafana", "그라파나", "datasource", "데이터소스", "argocd", "jenkins", "keycloak", "교차"]):
            for shared_ch in ("sadmin", "cloit-in-devops"):
                if shared_ch not in target_channels:
                    target_channels.append(shared_ch)
        # 보안/취약점(CVE, Brotli, OpenJDK, Node.js, WAF 등)은 전사 공통 대응 이슈이므로 DQA/DHS/공통 운영 채널을 함께 탐색
        is_security_topic = any(
            k in combined_q_lower
            for k in ["취약점", "보안취약점", "cve", "보안", "패치", "정보보호", "보안점검", "모의해킹", "원격코드", "waf", "armor", "brotli", "openjdk", "nodejs", "node.js", "bun", "node2shell"]
        )
        if is_security_topic:
            for vuln_ch in ("dqa_bespin_ops", "dhs-op", "dhs-jira-noti", "dqa-mits", "sadmin", "cloit-in-devops"):
                if vuln_ch not in target_channels:
                    target_channels.append(vuln_ch)

        # 검색 키워드 추출 (도메인 형태 토큰 예: play.google.com 우선 보존)
        domain_tokens = [m.group(0).lower() for m in re.finditer(r'[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+', query or "")]
        kw_list = extract_search_keywords(query or "")
        keywords: List[str] = list(domain_tokens)
        for k in kw_list:
            kl = k.lower()
            if len(kl) >= 2 and kl.upper() not in ("DQA", "SCOUTER", "DHS", "BDA") and kl not in keywords:
                keywords.append(kl)
            if "보안취약점" in kl and "취약점" not in keywords:
                keywords.append("취약점")
        # 원본 쿼리에서 BDP 티켓 번호나 주요 영문 토큰 보강 (일반 불용어 제외)
        extra_tokens = re.findall(r'[A-Za-z0-9_-]{3,}', query or "")
        for tok in extra_tokens:
            tl = tok.lower()
            if tl not in keywords and tl not in ("dqa", "scouter", "dhs", "bda") and tl not in SEARCH_STOP_WORDS and tok.upper() not in SEARCH_STOP_WORDS:
                keywords.append(tl)

        # 의미 확장 키워드(semantic_terms): 질문 단어와 달라도 본문 맥락에 등장하는 연관 기술/보안 어휘
        semantic_terms: List[str] = []
        for sk in (semantic_keywords or []):
            for sub in re.findall(r'[A-Za-z0-9가-힣._-]+', str(sk).lower()):
                if len(sub) >= 2 and sub not in keywords and sub not in semantic_terms and sub not in SEARCH_STOP_WORDS and sub not in ("dqa", "scouter", "dhs", "bda"):
                    semantic_terms.append(sub)
        if is_security_topic:
            for sec_syn in ("보안", "보안패치", "보안조치", "보안점검", "cve-", "패치", "정보보호", "원격코드", "취약점", "조치"):
                if sec_syn not in keywords and sec_syn not in semantic_terms:
                    semantic_terms.append(sec_syn)

        low_signal_fs_kws = {
            "접근", "권한", "설정", "변경", "연동", "조회", "읽기", "쓰기", "생성", "삭제", "부여",
            "계정", "그룹", "서비스", "데이터", "서버", "환경", "로그",
            "dev", "stg", "prd", "prod", "gcp", "aws", "roles", "role", "bq",
        }

        embed_parts = target_projects + domain_tokens + kw_list + semantic_terms[:4]
        embed_query_text = " ".join(embed_parts) if embed_parts else (query or "")

        # 1. 벡터 임베딩 & 운영 채널 문서 조회를 비동기 병렬 실행
        vec_task = asyncio.create_task(self.get_query_embedding(embed_query_text))
        channel_docs_task = asyncio.to_thread(self._fetch_channels_sync, target_channels)

        query_vec, channel_docs = await asyncio.gather(vec_task, channel_docs_task)

        vector_docs: List[Dict[str, Any]] = []
        if query_vec:
            vector_docs = await asyncio.to_thread(self._vector_search_sync, query_vec, max(limit * 4, 16))

        # 2. 하이브리드 스코어링 (키워드 정합성 + 의미 확장 매칭 + 과제 정합성 + 벡터 보조 + 댓글/최신성)
        broad_kor_modifiers = {"조치", "점검", "패치", "보안", "취약점", "보안취약점", "대응", "업데이트", "적용", "방법"}
        has_specific_kws = any(k not in low_signal_fs_kws and k not in broad_kor_modifiers for k in keywords)
        target_proj_lows = [tp.lower() for tp in target_projects]
        target_proj_channels_set = set()
        for tp in target_projects:
            target_proj_channels_set.update(PROJECT_OPS_CHANNELS.get(tp, []))
        scored_map: Dict[str, Dict[str, Any]] = {}

        def _compute_doc_signal(doc_obj: Dict[str, Any]) -> tuple[float, int]:
            text_lower = (doc_obj.get("text") or "").lower()
            summary_lower = (doc_obj.get("summary") or "").lower()
            matched_kws = [k for k in keywords if k in text_lower or k in summary_lower]
            matched_sems = [sk for sk in semantic_terms if sk in text_lower or sk in summary_lower]
            if not matched_kws and not matched_sems:
                return 0.0, 0

            kw_score = 0.0
            for k in matched_kws:
                is_high_signal = k not in low_signal_fs_kws and k not in broad_kor_modifiers and (len(k) >= 3 or "_" in k or "-" in k)
                if "." in k or k.startswith("bdp-") or "_" in k or (k.count("-") >= 2 and len(k) >= 10):
                    kw_score += 1.35
                elif is_high_signal and re.match(r'^[a-z0-9-]+$', k):
                    kw_score += 1.25 if k in summary_lower else 1.00
                elif is_high_signal:
                    kw_score += 0.75 if k in summary_lower else 0.55
                elif k in broad_kor_modifiers:
                    # 구체적 영문 솔루션명이 없는 순수 한글 주제 질의(예: '취약점 조치')일 때는 해당 어휘가 핵심 앵커 역할
                    if has_specific_kws:
                        kw_score += 0.35 if k in summary_lower else 0.25
                    else:
                        kw_score += 0.95 if k in summary_lower else 0.75
                else:
                    kw_score += 0.25 if k in summary_lower else 0.15

            # 의미 확장 개념 매칭 가중치 ('취약점' 검색 시 '보안 패치', 'CVE-', '정보보호' 등 포함 스레드 구제)
            for sk in matched_sems[:4]:
                kw_score += 0.50 if sk in summary_lower else 0.35

            if len(matched_kws) + len(matched_sems) >= 2:
                kw_score += 0.25

            # 질문에서 특정 과제(DQA/DHS/SCOUTER)를 지목한 경우 해당 과제 채널/본문 문서 우대
            proj_bonus = 0.0
            if target_proj_lows:
                ch_name = doc_obj.get("channel", "")
                if any(tpl in summary_lower or tpl in text_lower[:400] for tpl in target_proj_lows):
                    proj_bonus += 0.30
                elif ch_name in target_proj_channels_set:
                    proj_bonus += 0.15

            reply_cnt = int(doc_obj.get("reply_count") or 0)
            reply_boost = min(0.35, reply_cnt * 0.04)

            created_at = str(doc_obj.get("created_at") or "")
            if created_at.startswith("2026-11"):
                recency_boost = 0.80
            elif created_at.startswith("2026"):
                recency_boost = 0.45
            elif created_at.startswith("2025"):
                recency_boost = 0.18
            else:
                recency_boost = 0.0

            is_daily_digest = "일일 모니터링" in summary_lower and reply_cnt == 0
            digest_penalty = -0.50 if is_daily_digest else 0.0
            return kw_score + proj_bonus + reply_boost + recency_boost + digest_penalty, len(matched_kws) + len(matched_sems)

        # (A) 벡터 검색 결과 반영 (단순 벡터 유사도만으로 키워드 매칭 문서를 밀어내지 않도록 보조 가중치 부여)
        for item in vector_docs:
            doc_id = item.get("id", "")
            if not doc_id:
                continue
            rank = item.get("_vector_rank", 10)
            base_score = max(0.15, 0.45 - (rank * 0.02))
            ch = item.get("channel", "")
            if ch in target_channels:
                base_score += 0.10
            elif "alarm" in ch or "alert" in ch:
                base_score -= 0.10

            doc_signal, match_cnt = _compute_doc_signal(item)
            item["_score"] = base_score + doc_signal
            item["_kw_matches"] = match_cnt
            scored_map[doc_id] = item

        # (B) 운영 채널 문서 키워드 매칭 반영
        for doc in channel_docs:
            doc_id = doc.get("id", "")
            if not doc_id:
                continue
            if doc_id in scored_map:
                # 이미 (A)에서 키워드 점수가 반영되었으므로 채널 일치 가점만 보정
                continue
            doc_signal, match_cnt = _compute_doc_signal(doc)
            if match_cnt == 0 or doc_signal < 0.25:
                continue
            doc_copy = dict(doc)
            doc_copy["_score"] = doc_signal
            doc_copy["_kw_matches"] = match_cnt
            scored_map[doc_id] = doc_copy

        # 3. 점수순 정렬 및 상위 문서 포맷팅 (특정 과제 미지정 전사 질의 시 채널 다양성 균형 적용)
        ranked = sorted(
            scored_map.values(),
            key=lambda x: (x.get("_score", 0.0), str(x.get("created_at", ""))),
            reverse=True
        )
        if not target_projects and len(ranked) > limit:
            diverse_ranked: List[Dict[str, Any]] = []
            ch_counts: Dict[str, int] = {}
            overflow_ranked: List[Dict[str, Any]] = []
            for item in ranked:
                ch_n = item.get("channel") or "unknown"
                if ch_counts.get(ch_n, 0) < 2:
                    diverse_ranked.append(item)
                    ch_counts[ch_n] = ch_counts.get(ch_n, 0) + 1
                else:
                    overflow_ranked.append(item)
            ranked = diverse_ranked + overflow_ranked

        formatted_docs: List[Dict[str, Any]] = []
        seen_summaries = set()
        for d in ranked:
            summary_clean = self.clean_slack_text(d.get("summary") or "")
            # 동일한 봇 알람 중복 제거
            dedup_key = summary_clean[:60]
            if dedup_key in seen_summaries:
                continue
            seen_summaries.add(dedup_key)

            channel = d.get("channel", "unknown")
            created_at = str(d.get("created_at") or "")
            date_only = created_at[:10] if len(created_at) >= 10 else created_at
            author = d.get("author", "담당자")
            reply_count = int(d.get("reply_count") or 0)
            proj = infer_project_from_channel(channel)
            full_clean = self.clean_slack_text(d.get("text") or "")
            matched_excerpt = self.extract_thread_excerpt(full_clean, keywords + semantic_terms, max_len=2000)

            # 스레드 원문이 길 경우 앞부분(요청 개요) + 매칭된 핵심 댓글 구간을 함께 보존
            if len(full_clean) > 2500 and matched_excerpt and matched_excerpt not in full_clean[:2000]:
                content_clean = full_clean[:1500] + "\n\n--- [질문 키워드 매칭 스레드 핵심 댓글 발췌] ---\n" + matched_excerpt
            else:
                content_clean = full_clean[:4500]

            formatted_docs.append({
                "id": d.get("id"),
                "source_type": "firestore",
                "project": proj,
                "channel": channel,
                "author": author,
                "date": date_only,
                "created_at": created_at,
                "reply_count": reply_count,
                "title": f"[Slack #{channel}] {summary_clean[:78]}",
                "summary": summary_clean,
                "matched_excerpt": matched_excerpt,
                "content": content_clean,
                "score": round(float(d.get("_score", 0.0)), 3),
            })
            if len(formatted_docs) >= limit:
                break

        source_mode = "firestore_vector_hybrid" if vector_docs else "firestore_channel_hybrid"
        return {
            "status": "success",
            "source": source_mode,
            "project_id": self.project_id,
            "collection": self.collection_name,
            "project_scope": scoped_project,
            "documents": formatted_docs,
        }

    async def get_recent_project_activities(
        self,
        project_scope: str,
        start_date: str,
        end_date: Optional[str] = None,
        limit: int = 8,
    ) -> List[Dict[str, Any]]:
        """
        지정된 과제(DQA, DHS, SCOUTER, BDA)의 운영 슬랙 채널에서
        특정 기간(start_date ~ end_date) 동안 신규 생성되었거나 신규 댓글 논의가 진행된
        주요 작업/티켓/이슈 스레드를 조회하여 요약용 구조로 반환합니다.
        """
        proj = (project_scope or "DQA").upper()
        channels = list(PROJECT_OPS_CHANNELS.get(proj, DEFAULT_COMMON_CHANNELS))
        # 단순 모니터링 알람 채널보다는 실제 작업·티켓·운영 논의 채널 우선
        channels = [c for c in channels if "monitor" not in c and "alert" not in c] or channels

        docs = await asyncio.to_thread(self._fetch_channels_sync, channels)
        if not docs:
            return []

        candidates: List[Dict[str, Any]] = []
        daily_check_count = 0

        for d in docs:
            created_at = str(d.get("created_at") or "")
            raw_text = str(d.get("text") or "")
            summary_raw = str(d.get("summary") or "")

            # 스레드 본문 내 댓글 시각('• [YYYY-MM-DD HH:MM:SS ...]')까지 스캔하여 최근 활동 일시 추출
            reply_timestamps = re.findall(r'• \[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})', raw_text)
            latest_ts = max([created_at] + reply_timestamps) if (created_at or reply_timestamps) else ""
            latest_date = latest_ts[:10] if len(latest_ts) >= 10 else ""

            if not latest_date or latest_date < start_date:
                continue
            if end_date and latest_date > end_date:
                continue

            # 반복적인 일일 대시보드 상시 점검(댓글 0건)은 최대 1건만 대표로 남기고 실제 엔지니어링 작업을 우선 노출
            is_routine_check = "점검 항목" in summary_raw and ("Dashboard" in summary_raw or "점검 결과" in summary_raw)
            reply_count = int(d.get("reply_count") or 0)
            if is_routine_check and reply_count == 0:
                if daily_check_count >= 1:
                    continue
                daily_check_count += 1

            full_clean = self.clean_slack_text(raw_text)
            summary_clean = self.clean_slack_text(summary_raw)

            # 해당 기간(start_date 이후)에 작성된 댓글 블록만 우선 발췌
            recent_reply_blocks: List[str] = []
            if "--- 스레드 댓글" in full_clean:
                replies_part = full_clean.split("--- 스레드 댓글", 1)[1]
                blocks = re.split(r'(?=• \[\d{4}-\d{2}-\d{2})', replies_part)
                for b in blocks:
                    b_s = b.strip()
                    m_dt = re.match(r'^• \[(\d{4}-\d{2}-\d{2})', b_s)
                    if m_dt and m_dt.group(1) >= start_date:
                        # 단순 Jira 상태 자동 업데이트 로그('Update. issue_...')보다 사람이 작성한 댓글이나 핵심 티켓 정보 우대
                        recent_reply_blocks.append(b_s)

            if recent_reply_blocks:
                human_blocks = [b for b in recent_reply_blocks if "Update. `issue_" not in b]
                chosen_blocks = human_blocks[-4:] if human_blocks else recent_reply_blocks[-3:]
                matched_excerpt = "\n".join(chosen_blocks)[:1200]
            else:
                matched_excerpt = full_clean[:800]

            # 중요도 가산점 (BDP 티켓 언급, 댓글 논의 활발, 완료/공지/취약점/작업 키워드)
            priority_score = 0.0
            if re.search(r'BDP-\d{5,6}', full_clean, re.I):
                priority_score += 2.0
            if any(k in full_clean for k in ["[공지]", "[완료]", "취약점", "업그레이드", "배포", "작업계획서", "정리", "생성", "변경", "패치"]):
                priority_score += 1.5
            if is_routine_check:
                priority_score -= 2.0
            priority_score += min(1.5, reply_count * 0.15)

            ch = d.get("channel", "unknown")
            candidates.append({
                "id": d.get("id"),
                "source_type": "firestore",
                "project": proj,
                "channel": ch,
                "author": d.get("author", "담당자"),
                "date": latest_date,
                "created_at": latest_ts,
                "root_date": created_at[:10] if len(created_at) >= 10 else created_at,
                "reply_count": reply_count,
                "title": f"[Slack #{ch}] {summary_clean[:78]}",
                "summary": summary_clean,
                "matched_excerpt": matched_excerpt,
                "content": (full_clean[:1000] + "\n" + matched_excerpt)[:2500] if matched_excerpt not in full_clean[:1000] else full_clean[:2500],
                "score": round(priority_score, 2),
                "_sort_key": (latest_date, round(priority_score, 2), latest_ts),
            })

        candidates.sort(key=lambda x: x["_sort_key"], reverse=True)
        results = []
        seen_titles = set()
        for c in candidates:
            c.pop("_sort_key", None)
            dedup = c["summary"][:55]
            if dedup in seen_titles:
                continue
            seen_titles.add(dedup)
            results.append(c)
            if len(results) >= limit:
                break

        return results
