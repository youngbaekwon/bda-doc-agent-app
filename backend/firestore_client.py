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
from .outline_client import detect_project_scope, extract_search_keywords

load_dotenv()

logger = logging.getLogger(__name__)

try:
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
        "scouter-service-alert",
        "cloit-in-devops",
        "cloit-in-all",
    ],
    "DHS": [
        "dhs-op",
        "scouter-service-alert",
        "cloit-in-devops",
        "cloit-in-all",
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

        url = (
            f"https://aiplatform.googleapis.com/v1/projects/{self.project_id}"
            f"/locations/global/publishers/google/models/{self.embedding_model}:predict"
            f"?key={self.vertex_api_key}"
        )
        payload = {"instances": [{"content": clean_text}]}

        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.post(url, json=payload)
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
            # Firestore 'in' 필터는 최대 10개까지 지원
            batch_channels = missing_channels[:10]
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

        # 도메인이나 구체적인 키워드(길이 순/희소성 순)를 우선 탐색
        generic_kws = {"cloud", "run", "google", "com", "연결", "안되는데", "작업", "권한", "요청", "설정", "확인"}
        specific_kws = [k for k in keywords if k not in generic_kws]
        target_kws = specific_kws if specific_kws else keywords

        best_idx = -1
        best_hits = 0
        for idx, block in enumerate(reply_blocks):
            b_lower = block.lower()
            hits = sum(2 if "." in k else 1 for k in target_kws if k in b_lower)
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
    ) -> Dict[str, Any]:
        """
        사용자 질문 또는 작업계획서 요청에 대해 Firestore(`slack_embeddings`)에서
        가장 연관도 높은 사내 슬랙 스레드/운영 이력을 검색하여 반환합니다.
        """
        scoped_project = project_scope or detect_project_scope(query)
        target_channels = list(PROJECT_OPS_CHANNELS.get(scoped_project or "", DEFAULT_COMMON_CHANNELS))

        # 알람/장애/메모리/OOM 관련 키워드가 있으면 알람 채널도 후보에 추가
        q_lower = (query or "").lower()
        if scoped_project == "DQA" and any(k in q_lower for k in ["알람", "장애", "에러", "oom", "메모리", "실패", "alert"]):
            target_channels.extend(["dqa-gcp-alarm", "dqa-profile-alarm"])

        # 검색 키워드 추출 (도메인 형태 토큰 예: play.google.com 우선 보존)
        domain_tokens = [m.group(0).lower() for m in re.finditer(r'[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+', query or "")]
        kw_list = extract_search_keywords(query or "")
        keywords: List[str] = list(domain_tokens)
        for k in kw_list:
            kl = k.lower()
            if len(kl) >= 2 and kl.upper() not in ("DQA", "SCOUTER", "DHS", "BDA") and kl not in keywords:
                keywords.append(kl)
        # 원본 쿼리에서 BDP 티켓 번호나 주요 영문 토큰 보강
        extra_tokens = re.findall(r'[A-Za-z0-9_-]{3,}', query or "")
        for tok in extra_tokens:
            tl = tok.lower()
            if tl not in keywords and tl not in ("dqa", "scouter", "dhs", "bda"):
                keywords.append(tl)

        embed_query_text = " ".join(([scoped_project] if scoped_project else []) + domain_tokens + kw_list) if (domain_tokens or kw_list) else (query or "")

        # 1. 벡터 임베딩 & 운영 채널 문서 조회를 비동기 병렬 실행
        vec_task = asyncio.create_task(self.get_query_embedding(embed_query_text))
        channel_docs_task = asyncio.to_thread(self._fetch_channels_sync, target_channels)

        query_vec, channel_docs = await asyncio.gather(vec_task, channel_docs_task)

        vector_docs: List[Dict[str, Any]] = []
        if query_vec:
            vector_docs = await asyncio.to_thread(self._vector_search_sync, query_vec, max(limit * 4, 16))

        # 2. 하이브리드 스코어링 (벡터 유사도 순위 + 키워드 매칭 + 스레드 댓글 가산점 + 최신성)
        scored_map: Dict[str, Dict[str, Any]] = {}

        # (A) 벡터 검색 결과 반영
        for item in vector_docs:
            doc_id = item.get("id", "")
            if not doc_id:
                continue
            rank = item.get("_vector_rank", 10)
            base_score = max(0.3, 1.0 - (rank * 0.04))
            ch = item.get("channel", "")
            # 운영 논의 채널 가점, 단순 봇 알람 채널 감점
            if ch in target_channels:
                base_score += 0.25
            elif "alarm" in ch or "alert" in ch:
                base_score -= 0.15

            item["_score"] = base_score
            scored_map[doc_id] = item

        # (B) 운영 채널 문서 키워드 매칭 반영
        for doc in channel_docs:
            doc_id = doc.get("id", "")
            if not doc_id:
                continue
            text_lower = (doc.get("text") or "").lower()
            summary_lower = (doc.get("summary") or "").lower()

            matched_kws = [k for k in keywords if k in text_lower]
            if not matched_kws and doc_id not in scored_map:
                continue

            kw_score = 0.0
            for k in matched_kws:
                # 도메인(예: play.google.com)이나 티켓 번호 정확 매칭 시 높은 가중치 부여
                if "." in k or k.startswith("bdp-"):
                    kw_score += 1.2
                elif k in summary_lower:
                    kw_score += 0.35
                else:
                    kw_score += 0.22

            # 스레드 댓글(실제 답변/조치 내역)이 달린 대화 우대
            reply_cnt = int(doc.get("reply_count") or 0)
            reply_boost = min(0.25, reply_cnt * 0.05)

            # 최신성 가점 (2026년 대화 우대)
            created_at = str(doc.get("created_at") or "")
            recency_boost = 0.15 if created_at.startswith("2026") else (0.08 if created_at.startswith("2025") else 0.0)

            total_score = kw_score + reply_boost + recency_boost
            if doc_id in scored_map:
                scored_map[doc_id]["_score"] += total_score
            elif total_score >= 0.25:
                doc_copy = dict(doc)
                doc_copy["_score"] = total_score
                scored_map[doc_id] = doc_copy

        # 3. 점수순 정렬 및 상위 문서 포맷팅
        ranked = sorted(
            scored_map.values(),
            key=lambda x: (x.get("_score", 0.0), str(x.get("created_at", ""))),
            reverse=True
        )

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
            matched_excerpt = self.extract_thread_excerpt(full_clean, keywords, max_len=2000)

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
