import json
import logging
import re
from hashlib import sha256
from pathlib import Path
from typing import Literal, NotRequired, TypedDict

from research_agent.llm.lmstudio import LMStudioClient, local_client
from .ranking import STOPWORDS

logger = logging.getLogger(__name__)
CACHE_PATH = Path("data/cache/queries.jsonl")
SEED_LIMIT = 5
FALLBACK_WARNING = (
    "WARNING: query generation failed; only the topic is searched. "
    "Add queries with `research-agent scope` before approving."
)
SYSTEM_PROMPT = (
    "You are an expert literature-search strategist. Write research questions that a rigorous "
    "review of the topic must answer. Return an anchor of 1 to 3 words naming the system or "
    "material at the core of the topic, using its terms. Write exactly five scholarly search "
    "queries, each covering a different aspect of the topic. Prefer concrete techniques and named "
    "models over general phrases. Use 3 to 10 words per query, "
    "including the anchor when useful. Do not repeat the topic verbatim or use Boolean "
    "operators, quotes, or years. Optionally return phrases as six lists in order: one for "
    "the topic, then one for each proposed query. In each list give up to three exact "
    "technical phrases of two to four words from that query, the topic, or the scope "
    "questions or anchor. Use an empty list if none fit. Return only the JSON object."
)
SCHEMA = {
    "type": "object",
    "properties": {
        "anchor": {"type": "string"},
        "questions": {"type": "array", "items": {"type": "string"}, "minItems": 4, "maxItems": 5},
        "queries": {"type": "array", "items": {"type": "string"}, "minItems": 5, "maxItems": 5},
        "phrases": {"type": "array", "minItems": 6, "maxItems": 6, "items": {
            "type": "array", "maxItems": 3, "items": {"type": "string"},
        }},
    },
    "required": ["anchor", "questions", "queries"],
    "additionalProperties": False,
}


class QueryDetail(TypedDict):
    query: str
    branch: str
    anchor_appended: bool
    phrases: NotRequired[list[str]]


class QueryPlan(TypedDict):
    anchor: str | None
    questions: list[str]
    queries: list[str]
    query_details: list[QueryDetail]
    query_source: NotRequired[Literal["fallback"]]


def normalize_query(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", text.lower()))


def validated_phrases(value: object, *sources: str) -> list[str]:
    if not isinstance(value, list) or not 1 <= len(value) <= 3:
        return []
    texts = [f" {normalize_query(source)} " for source in sources]
    phrases = []
    for item in value:
        phrase = normalize_query(item) if isinstance(item, str) else ""
        if not 2 <= len(phrase.split()) <= 4 or not any(f" {phrase} " in text for text in texts):
            return []
        phrases.append(phrase)
    return list(dict.fromkeys(phrases))


def arxiv_phrases(topic: str, plan: QueryPlan) -> dict[str, list[str]]:
    context = (topic, plan["anchor"] or "", *plan["questions"])
    return {
        detail["query"]: phrases
        for detail in plan["query_details"]
        if detail["query"] in plan["queries"]
        and (phrases := validated_phrases(detail.get("phrases"), detail["query"], *context))
    }


def prepare_query(suggestion: str, anchor: str, earlier: list[set[str]]) -> tuple[str, bool] | None:
    prepared = _prepare(suggestion, anchor, earlier)
    return None if isinstance(prepared, str) else prepared


def _prepare(suggestion: str, anchor: str, earlier: list[set[str]]) -> tuple[str, bool] | str:
    query = normalize_query(suggestion)
    if not query:
        return "empty normalized query"
    appended = bool(anchor) and not (set(query.split()) & (set(anchor.split()) - STOPWORDS))
    if appended:
        query = f"{query} {anchor}"
    words = query.split()
    terms = set(words)
    if not 3 <= len(words) <= 10:
        return "word limit (3 to 10 after anchoring)"
    if re.search(r"\b(?:AND|OR|NOT)\b", suggestion):
        return "Boolean operator"
    if any(re.fullmatch(r"(?:18|19|20)\d{2}", word) for word in words):
        return "year"
    if any(len(terms & other) / len(terms | other) >= 0.6 for other in earlier):
        return "duplicate or near-duplicate"
    return query, appended


def _select(topic_query: str, anchor: str, suggestions: object, rejected: list[dict],
            phrase_lists: object = None, questions: list[str] | None = None) -> list[QueryDetail]:
    selected: list[QueryDetail] = [{"query": topic_query, "branch": "topic", "anchor_appended": False}]
    if not isinstance(suggestions, list):
        return selected
    if isinstance(phrase_lists, list) and len(phrase_lists) == len(suggestions) + 1:
        context = (topic_query, anchor, *(questions or []))
        if phrases := validated_phrases(phrase_lists[0], *context):
            selected[0]["phrases"] = phrases
    else:
        phrase_lists = None
    earlier = [set(topic_query.split())]
    for index, suggestion in enumerate(suggestions):
        if index >= SEED_LIMIT or len(selected) == SEED_LIMIT:
            prepared = "seed limit reached"
        else:
            prepared = _prepare(suggestion, anchor, earlier) if isinstance(suggestion, str) else "not a string"
        if isinstance(prepared, str):
            rejected.append({"suggestion": suggestion, "reason": prepared})
            continue
        query, appended = prepared
        selected.append({"query": query, "branch": "free-form", "anchor_appended": appended})
        if phrase_lists is not None and (phrases := validated_phrases(phrase_lists[index + 1], query, *context)):
            selected[-1]["phrases"] = phrases
        earlier.append(set(query.split()))
    return selected


def _strings(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _cached(path: Path, key: str, topic_query: str) -> tuple[QueryPlan, list[dict]] | None:
    if not path.exists():
        return None
    with path.open(encoding="utf-8") as file:
        for line in file:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("key") == key:
                if row.get("query_source") == "fallback":
                    continue
                questions = _strings(row.get("questions"))
                queries = _strings(row.get("queries"))
                anchor, details = row.get("anchor"), row.get("query_details")
                if (isinstance(anchor, str) and isinstance(details, list) and len(details) == len(queries)
                        and 4 <= len(questions) <= 5 and 4 <= len(queries) <= SEED_LIMIT and queries[0] == topic_query):
                    return ({"anchor": anchor, "questions": questions, "queries": queries, "query_details": details},
                            row.get("attempts", []))
    return None


def generate(
    topic: str,
    n_questions: int = 4,
    *,
    client: LMStudioClient | None = None,
    cache_path: Path = CACHE_PATH,
    diagnostics_path: Path | None = None,
) -> QueryPlan:
    topic_query = normalize_query(topic)
    if not topic_query:
        raise ValueError("Topic must contain at least one word.")
    if not 4 <= n_questions <= 5:
        raise ValueError("Request 4–5 research questions.")
    if client is None:
        with local_client() as local:
            return generate(topic, n_questions, client=local, cache_path=cache_path, diagnostics_path=diagnostics_path)

    prompt = json.dumps({
        "topic": topic, "question_count": n_questions,
    }, ensure_ascii=False)
    fingerprint = json.dumps([topic, client.model, SYSTEM_PROMPT, prompt, SCHEMA], sort_keys=True)
    key = sha256(fingerprint.encode("utf-8")).hexdigest()
    cached = _cached(cache_path, key, topic_query)

    def write_diagnostics(attempts: list[dict], outcome: str, *, from_cache: bool = False) -> None:
        if diagnostics_path is not None:
            diagnostics_path.write_text(json.dumps({
                "model": client.model, "outcome": outcome, "cached": from_cache, "attempts": attempts,
            }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if cached is not None:
        plan, attempts = cached
        write_diagnostics(attempts, "generated", from_cache=True)
        return plan

    questions = []
    anchor = None
    fallback_details = _select(topic_query, "", None, [])
    attempts = []

    def finish(plan: QueryPlan, outcome: str) -> QueryPlan:
        write_diagnostics(attempts, outcome)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        with cache_path.open("a+b") as file:
            file.seek(0, 2)
            if file.tell():
                file.seek(-1, 2)
                if file.read(1) != b"\n":
                    file.write(b"\n")
            file.write((json.dumps({"key": key, **plan, "attempts": attempts}, ensure_ascii=False) + "\n").encode("utf-8"))
        return plan

    for number in range(1, 3):
        rejected = []
        attempt = {"attempt": number, "rejected": rejected}
        attempts.append(attempt)
        try:
            response = client.chat_json(SYSTEM_PROMPT, prompt, SCHEMA)
        except Exception as error:
            attempt.update(raw_responses=getattr(client, "last_chat_responses", []), reason=type(error).__name__)
            write_diagnostics(attempts, "error")
            raise
        attempt.update(response=response, raw_responses=getattr(client, "last_chat_responses", []))
        proposed_questions = _strings(response.get("questions"))[:n_questions]
        if len(proposed_questions) >= 4:
            questions = proposed_questions
        raw_anchor = response.get("anchor")
        proposed_anchor = normalize_query(raw_anchor) if isinstance(raw_anchor, str) else ""
        if not 1 <= len(proposed_anchor.split()) <= 3 or not (set(proposed_anchor.split()) - STOPWORDS):
            reason = "invalid JSON" if response.get("error") else "missing or invalid anchor"
            attempt["reason"] = reason
            if isinstance(suggestions := response.get("queries"), list):
                rejected.extend({"suggestion": value, "reason": reason} for value in suggestions)
            write_diagnostics(attempts, "retrying")
            continue
        anchor = proposed_anchor
        details = _select(topic_query, anchor, response.get("queries"), rejected, response.get("phrases"), questions)
        if len(details) >= 4 and len(questions) >= 4:
            result: QueryPlan = {
                "anchor": anchor, "questions": questions,
                "queries": [detail["query"] for detail in details], "query_details": details,
            }
            return finish(result, "generated")
        attempt["reason"] = "fewer than four usable queries" if len(details) < 4 else "fewer than four usable questions"
        write_diagnostics(attempts, "retrying")
    logger.warning("Query generation did not produce a usable plan after two attempts. Using the topic alone.")
    return finish({
        "anchor": anchor, "questions": questions, "queries": [topic_query],
        "query_details": fallback_details, "query_source": "fallback",
    }, "fallback")
