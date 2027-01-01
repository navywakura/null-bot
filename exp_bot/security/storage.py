"""SQLite WAL document store (Motor-compatible) and in-memory cache for Null security."""

from __future__ import annotations

import copy
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional, Union


class DuplicateKeyError(Exception):
    """Raised when an insert or update violates a unique collection index."""


_DT_MARKER = "__sec_datetime__"
_LEGACY_DT_MARKER = "__ng_datetime__"


def _encode_value(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return {_DT_MARKER: obj.isoformat()}
    if isinstance(obj, dict):
        return {str(k): _encode_value(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_encode_value(v) for v in obj]
    return obj


def _decode_value(obj: Any) -> Any:
    if isinstance(obj, dict):
        if len(obj) == 1 and (_DT_MARKER in obj or _LEGACY_DT_MARKER in obj):
            raw = obj.get(_DT_MARKER, obj.get(_LEGACY_DT_MARKER))
            if isinstance(raw, str):
                try:
                    return datetime.fromisoformat(raw)
                except ValueError:
                    return raw
            return raw
        return {k: _decode_value(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_decode_value(v) for v in obj]
    return obj


def _dumps(doc: dict[str, Any]) -> str:
    return json.dumps(_encode_value(doc), ensure_ascii=False)


def _loads(raw: str) -> dict[str, Any]:
    return _decode_value(json.loads(raw))


def _get_nested(doc: dict[str, Any], dotted_key: str) -> tuple[bool, Any]:
    if dotted_key in doc:
        return True, doc[dotted_key]
    parts = dotted_key.split(".")
    cur: Any = doc
    for part in parts:
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return False, None
    return True, cur


def _set_nested(doc: dict[str, Any], dotted_key: str, value: Any) -> None:
    parts = dotted_key.split(".")
    cur = doc
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value


def _unset_nested(doc: dict[str, Any], dotted_key: str) -> None:
    parts = dotted_key.split(".")
    cur = doc
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            return
        cur = nxt
    cur.pop(parts[-1], None)


def _match_condition(exists: bool, actual: Any, cond: Any) -> bool:
    if isinstance(cond, dict) and any(str(k).startswith("$") for k in cond):
        for op, expected in cond.items():
            if op == "$exists":
                if bool(expected) != exists:
                    return False
            elif op == "$ne":
                if exists and actual == expected:
                    return False
            elif op == "$in":
                if not exists:
                    return False
                if isinstance(actual, list):
                    if not any(item in expected for item in actual):
                        return False
                elif actual not in expected:
                    return False
            elif op == "$nin":
                if exists:
                    if isinstance(actual, list):
                        if any(item in expected for item in actual):
                            return False
                    elif actual in expected:
                        return False
            elif op == "$gt":
                if not exists or actual is None or not (actual > expected):
                    return False
            elif op == "$gte":
                if not exists or actual is None or not (actual >= expected):
                    return False
            elif op == "$lt":
                if not exists or actual is None or not (actual < expected):
                    return False
            elif op == "$lte":
                if not exists or actual is None or not (actual <= expected):
                    return False
            elif op == "$regex":
                if not exists or not isinstance(actual, str):
                    return False
                flags = re.IGNORECASE if "i" in str(cond.get("$options", "")) else 0
                if not re.search(expected, actual, flags):
                    return False
            elif op == "$options":
                continue
        return True

    if not exists:
        return cond is None
    if isinstance(actual, list) and not isinstance(cond, list):
        return cond in actual
    return actual == cond


def _matches_filter(doc: dict[str, Any], flt: Optional[dict[str, Any]]) -> bool:
    if not flt:
        return True
    for key, expected in flt.items():
        if key == "$or":
            if not any(_matches_filter(doc, sub) for sub in expected):
                return False
            continue
        if key == "$and":
            if not all(_matches_filter(doc, sub) for sub in expected):
                return False
            continue
        exists, actual = _get_nested(doc, key)
        if not _match_condition(exists, actual, expected):
            return False
    return True


def _apply_projection(doc: dict[str, Any], projection: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not projection:
        return copy.deepcopy(doc)
    include_keys = {k for k, v in projection.items() if v}
    exclude_keys = {k for k, v in projection.items() if not v}
    if include_keys:
        out: dict[str, Any] = {}
        if "_id" not in exclude_keys and "_id" in doc:
            out["_id"] = copy.deepcopy(doc["_id"])
        for k in include_keys:
            if k in doc:
                out[k] = copy.deepcopy(doc[k])
        return out
    out = copy.deepcopy(doc)
    for k in exclude_keys:
        out.pop(k, None)
    return out


def _apply_update(doc: dict[str, Any], update: dict[str, Any], is_insert: bool = False) -> dict[str, Any]:
    if not any(str(k).startswith("$") for k in update):
        new_doc = copy.deepcopy(update)
        if "_id" not in new_doc and "_id" in doc:
            new_doc["_id"] = doc["_id"]
        return new_doc

    res = copy.deepcopy(doc)

    if is_insert and "$setOnInsert" in update:
        for k, v in update["$setOnInsert"].items():
            _set_nested(res, k, copy.deepcopy(v))

    if "$set" in update:
        for k, v in update["$set"].items():
            _set_nested(res, k, copy.deepcopy(v))

    if "$unset" in update:
        for k in update["$unset"].keys():
            _unset_nested(res, k)

    if "$inc" in update:
        for k, delta in update["$inc"].items():
            exists, cur = _get_nested(res, k)
            base = cur if exists and isinstance(cur, (int, float)) else 0
            _set_nested(res, k, base + delta)

    if "$push" in update:
        for k, val in update["$push"].items():
            exists, cur = _get_nested(res, k)
            arr = list(cur) if exists and isinstance(cur, list) else []
            if isinstance(val, dict) and "$each" in val:
                arr.extend(copy.deepcopy(val["$each"]))
            else:
                arr.append(copy.deepcopy(val))
            _set_nested(res, k, arr)

    if "$addToSet" in update:
        for k, val in update["$addToSet"].items():
            exists, cur = _get_nested(res, k)
            arr = list(cur) if exists and isinstance(cur, list) else []
            items = val["$each"] if isinstance(val, dict) and "$each" in val else [val]
            for item in items:
                if item not in arr:
                    arr.append(copy.deepcopy(item))
            _set_nested(res, k, arr)

    if "$pull" in update:
        for k, val in update["$pull"].items():
            exists, cur = _get_nested(res, k)
            if exists and isinstance(cur, list):
                if isinstance(val, dict):
                    arr = [x for x in cur if not (isinstance(x, dict) and _matches_filter(x, val))]
                else:
                    arr = [x for x in cur if x != val]
                _set_nested(res, k, arr)

    return res


def _seed_doc_from_filter(flt: Optional[dict[str, Any]]) -> dict[str, Any]:
    doc: dict[str, Any] = {}
    if not flt:
        return doc
    for k, v in flt.items():
        if str(k).startswith("$"):
            continue
        if isinstance(v, dict) and any(str(op).startswith("$") for op in v):
            continue
        _set_nested(doc, k, copy.deepcopy(v))
    return doc


@dataclass
class InsertResult:
    inserted_id: str


@dataclass
class UpdateResult:
    matched_count: int
    modified_count: int
    upserted_id: Optional[str] = None


@dataclass
class DeleteResult:
    deleted_count: int


class SecurityCursor:
    """Async/sync Motor-compatible cursor over a SecurityCollection."""

    def __init__(
        self,
        collection: "SecurityCollection",
        flt: Optional[dict[str, Any]],
        projection: Optional[dict[str, Any]] = None,
    ) -> None:
        self._collection = collection
        self._filter = flt or {}
        self._projection = projection
        self._sorts: list[tuple[str, int]] = []
        self._limit: Optional[int] = None
        self._skip: int = 0
        self._iter_cache: Optional[list[dict[str, Any]]] = None
        self._iter_pos: int = 0

    def sort(self, key_or_list: Any, direction: int = 1) -> "SecurityCursor":
        if isinstance(key_or_list, list):
            self._sorts.extend(key_or_list)
        elif isinstance(key_or_list, tuple):
            self._sorts.append(key_or_list)
        else:
            self._sorts.append((str(key_or_list), int(direction)))
        return self

    def limit(self, count: int) -> "SecurityCursor":
        self._limit = int(count)
        return self

    def skip(self, count: int) -> "SecurityCursor":
        self._skip = max(0, int(count))
        return self

    def _materialize(self) -> list[dict[str, Any]]:
        docs = self._collection.find_sync(self._filter)
        for field, direction in reversed(self._sorts):
            reverse = int(direction) < 0

            def _sort_key(item: dict[str, Any], f: str = field) -> tuple[int, Any]:
                exists, val = _get_nested(item, f)
                if not exists or val is None:
                    return (0, "")
                if isinstance(val, datetime):
                    dt = val if val.tzinfo else val.replace(tzinfo=timezone.utc)
                    return (1, dt.timestamp())
                if isinstance(val, (int, float)):
                    return (1, float(val))
                return (1, str(val))

            docs.sort(key=_sort_key, reverse=reverse)

        if self._skip:
            docs = docs[self._skip :]
        if self._limit is not None and self._limit > 0:
            docs = docs[: self._limit]

        return [_apply_projection(d, self._projection) for d in docs]

    def to_list_sync(self, length: Optional[int] = None) -> list[dict[str, Any]]:
        docs = self._materialize()
        if length is not None and length >= 0:
            return docs[:length]
        return docs

    async def to_list(self, length: Optional[int] = None) -> list[dict[str, Any]]:
        return self.to_list_sync(length=length)

    def __iter__(self):
        return iter(self._materialize())

    def __aiter__(self) -> "SecurityCursor":
        self._iter_cache = self._materialize()
        self._iter_pos = 0
        return self

    async def __anext__(self) -> dict[str, Any]:
        if self._iter_cache is None:
            self._iter_cache = self._materialize()
            self._iter_pos = 0
        if self._iter_pos >= len(self._iter_cache):
            raise StopAsyncIteration
        item = self._iter_cache[self._iter_pos]
        self._iter_pos += 1
        return item


class SecurityCollection:
    """SQLite-backed document collection with Motor-compatible async and sync methods."""

    def __init__(self, db: "SecurityDB", name: str) -> None:
        self._db = db
        self.name = name
        self._unique_indexes: list[tuple[str, ...]] = []

    def _check_unique(self, candidate: dict[str, Any], ignore_id: Optional[str] = None) -> None:
        if not self._unique_indexes:
            return
        rows = self._db._all_docs_sync(self.name)
        for fields in self._unique_indexes:
            cand_vals = tuple(_get_nested(candidate, f)[1] for f in fields)
            if all(v is None for v in cand_vals):
                continue
            for doc_id, existing in rows:
                if ignore_id is not None and doc_id == ignore_id:
                    continue
                ex_vals = tuple(_get_nested(existing, f)[1] for f in fields)
                if ex_vals == cand_vals:
                    raise DuplicateKeyError(f"Duplicate key on {self.name}{fields}: {cand_vals}")

    # ---------- Sync API ----------

    def create_index_sync(
        self,
        keys: Iterable[tuple[str, int]],
        unique: bool = False,
        name: Optional[str] = None,
    ) -> str:
        fields = tuple(k for k, _ in keys)
        if unique and fields not in self._unique_indexes:
            self._unique_indexes.append(fields)
        return name or "_".join(fields)

    def find_sync(
        self,
        flt: Optional[dict[str, Any]] = None,
        projection: Optional[dict[str, Any]] = None,
    ) -> list[dict[str, Any]]:
        docs = []
        for _, doc in self._db._all_docs_sync(self.name):
            if _matches_filter(doc, flt):
                docs.append(_apply_projection(doc, projection) if projection else doc)
        return docs

    def find_one_sync(
        self,
        flt: Optional[dict[str, Any]] = None,
        projection: Optional[dict[str, Any]] = None,
    ) -> Optional[dict[str, Any]]:
        for _, doc in self._db._all_docs_sync(self.name):
            if _matches_filter(doc, flt):
                return _apply_projection(doc, projection)
        return None

    def insert_one_sync(self, doc: dict[str, Any]) -> InsertResult:
        item = copy.deepcopy(doc)
        doc_id = str(item.get("_id") or uuid.uuid4().hex)
        item["_id"] = doc_id
        with self._db._lock:
            self._check_unique(item)
            self._db._put_doc_sync(self.name, doc_id, item)
        return InsertResult(inserted_id=doc_id)

    def update_one_sync(
        self,
        flt: dict[str, Any],
        update: dict[str, Any],
        upsert: bool = False,
    ) -> UpdateResult:
        with self._db._lock:
            for doc_id, existing in self._db._all_docs_sync(self.name):
                if _matches_filter(existing, flt):
                    updated = _apply_update(existing, update, is_insert=False)
                    updated["_id"] = doc_id
                    self._check_unique(updated, ignore_id=doc_id)
                    self._db._put_doc_sync(self.name, doc_id, updated)
                    return UpdateResult(matched_count=1, modified_count=1)

            if upsert:
                base = _seed_doc_from_filter(flt)
                created = _apply_update(base, update, is_insert=True)
                doc_id = str(created.get("_id") or uuid.uuid4().hex)
                created["_id"] = doc_id
                self._check_unique(created)
                self._db._put_doc_sync(self.name, doc_id, created)
                return UpdateResult(matched_count=0, modified_count=0, upserted_id=doc_id)

            return UpdateResult(matched_count=0, modified_count=0)

    def update_many_sync(self, flt: dict[str, Any], update: dict[str, Any]) -> UpdateResult:
        matched = 0
        with self._db._lock:
            for doc_id, existing in self._db._all_docs_sync(self.name):
                if _matches_filter(existing, flt):
                    updated = _apply_update(existing, update, is_insert=False)
                    updated["_id"] = doc_id
                    self._check_unique(updated, ignore_id=doc_id)
                    self._db._put_doc_sync(self.name, doc_id, updated)
                    matched += 1
        return UpdateResult(matched_count=matched, modified_count=matched)

    def find_one_and_update_sync(
        self,
        flt: dict[str, Any],
        update: dict[str, Any],
        upsert: bool = False,
        return_document: Any = None,
    ) -> Optional[dict[str, Any]]:
        want_after = str(return_document).lower().endswith("after") or return_document is True
        with self._db._lock:
            for doc_id, existing in self._db._all_docs_sync(self.name):
                if _matches_filter(existing, flt):
                    updated = _apply_update(existing, update, is_insert=False)
                    updated["_id"] = doc_id
                    self._check_unique(updated, ignore_id=doc_id)
                    self._db._put_doc_sync(self.name, doc_id, updated)
                    return copy.deepcopy(updated if want_after else existing)

            if upsert:
                base = _seed_doc_from_filter(flt)
                created = _apply_update(base, update, is_insert=True)
                doc_id = str(created.get("_id") or uuid.uuid4().hex)
                created["_id"] = doc_id
                self._check_unique(created)
                self._db._put_doc_sync(self.name, doc_id, created)
                return copy.deepcopy(created) if want_after else None

            return None

    def delete_one_sync(self, flt: dict[str, Any]) -> DeleteResult:
        with self._db._lock:
            for doc_id, existing in self._db._all_docs_sync(self.name):
                if _matches_filter(existing, flt):
                    self._db._del_doc_sync(self.name, doc_id)
                    return DeleteResult(deleted_count=1)
        return DeleteResult(deleted_count=0)

    def delete_many_sync(self, flt: dict[str, Any]) -> DeleteResult:
        count = 0
        with self._db._lock:
            for doc_id, existing in self._db._all_docs_sync(self.name):
                if _matches_filter(existing, flt):
                    self._db._del_doc_sync(self.name, doc_id)
                    count += 1
        return DeleteResult(deleted_count=count)

    def count_documents_sync(self, flt: Optional[dict[str, Any]] = None) -> int:
        return len(self.find_sync(flt))

    def drop_sync(self) -> None:
        with self._db._lock:
            self._db._drop_collection_sync(self.name)

    # ---------- Async Motor-compatible API ----------

    async def create_index(
        self,
        keys: Iterable[tuple[str, int]],
        unique: bool = False,
        name: Optional[str] = None,
    ) -> str:
        return self.create_index_sync(keys, unique=unique, name=name)

    def find(
        self,
        flt: Optional[dict[str, Any]] = None,
        projection: Optional[dict[str, Any]] = None,
    ) -> SecurityCursor:
        return SecurityCursor(self, flt, projection)

    async def find_one(
        self,
        flt: Optional[dict[str, Any]] = None,
        projection: Optional[dict[str, Any]] = None,
    ) -> Optional[dict[str, Any]]:
        return self.find_one_sync(flt, projection)

    async def insert_one(self, doc: dict[str, Any]) -> InsertResult:
        return self.insert_one_sync(doc)

    async def update_one(
        self,
        flt: dict[str, Any],
        update: dict[str, Any],
        upsert: bool = False,
    ) -> UpdateResult:
        return self.update_one_sync(flt, update, upsert=upsert)

    async def update_many(self, flt: dict[str, Any], update: dict[str, Any]) -> UpdateResult:
        return self.update_many_sync(flt, update)

    async def find_one_and_update(
        self,
        flt: dict[str, Any],
        update: dict[str, Any],
        upsert: bool = False,
        return_document: Any = None,
    ) -> Optional[dict[str, Any]]:
        return self.find_one_and_update_sync(flt, update, upsert=upsert, return_document=return_document)

    async def delete_one(self, flt: dict[str, Any]) -> DeleteResult:
        return self.delete_one_sync(flt)

    async def delete_many(self, flt: dict[str, Any]) -> DeleteResult:
        return self.delete_many_sync(flt)

    async def count_documents(self, flt: Optional[dict[str, Any]] = None) -> int:
        return self.count_documents_sync(flt)

    async def drop(self) -> None:
        self.drop_sync()


SAFE_AUTO_BLACKLIST_IDS: frozenset[int] = frozenset(
    {
        155149108183695360,  # Dyno
        159985870458322944,  # MEE6
        172002275412279296,  # Tatsu
        204255221017214977,  # YAGPDB
        235148962103951360,  # Carl-bot
        270904126974590976,  # Dank Memer
        276060004262477825,  # Koya
        282859044593598464,  # ProBot
        292953664492929025,  # UnbelievaBoat
        297153970613387264,  # Loritta
        298822483060981760,  # Logger
        302050872383242240,  # DISBOARD
        429457053791158281,  # Nekotina
        432610292342587392,  # Mudae
        437808476106784770,  # Arcane
        466378653216014359,  # PluralKit
        491769129318088714,  # Statbot
        557628352828014614,  # Ticket Tool
        678344927997853742,  # Sapphire
        716390085896962058,  # Pokétwo
    }
)

DEFAULT_GLOBAL_BLACKLIST: tuple[dict[str, Any], ...] = (
    {
        "target_id": 1380251245121634545,
        "name": "Vigilax",
        "owner": "Serdan",
        "kind": "bot",
        "reason": "Bot de raid/nuke (Vigilax - Serdan)",
    },
    {
        "target_id": 1562911723567063110,
        "name": "Korika",
        "owner": "MSC",
        "kind": "bot",
        "reason": "Bot de raid/nuke (Korika - MSC)",
    },
    {
        "target_id": 1570890411780603994,
        "name": "Penelax / Penelax 2",
        "owner": "Serdan",
        "kind": "bot",
        "reason": "Bot de raid/nuke (Penelax / Penelax 2 - Serdan)",
    },
    {
        "target_id": 1559636633794383883,
        "name": "Mike Tyson",
        "owner": "Serdan",
        "kind": "user_app",
        "reason": "Aplicación de usuario maliciosa / raid (Mike Tyson - Serdan)",
    },
    {
        "target_id": 1574257781182169118,
        "name": "Divine Punishment",
        "owner": "PIV",
        "kind": "bot",
        "reason": "Bot de raid/nuke (Divine Punishment - PIV)",
    },
)


class SecurityDB:
    """Persistent SQLite WAL store for Null security collections."""

    def __init__(self, path: Union[Path, str]) -> None:
        self.path = Path(path)
        self._is_memory = str(path) == ":memory:"
        if not self._is_memory:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        if not self._is_memory and self.path.exists():
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute("PRAGMA busy_timeout=5000;")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sec_documents (
                collection TEXT NOT NULL,
                doc_id TEXT NOT NULL,
                payload TEXT NOT NULL,
                PRIMARY KEY (collection, doc_id)
            )
            """
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_sec_collection ON sec_documents (collection)"
        )
        self._conn.commit()
        self._collections: dict[str, SecurityCollection] = {}
        self._seed_default_global_blacklist()

    def _seed_default_global_blacklist(self) -> None:
        col = self.global_blacklist
        now = datetime.now(timezone.utc)
        for entry in DEFAULT_GLOBAL_BLACKLIST:
            tid = int(entry["target_id"])
            if col.find_one_sync({"target_id": tid}) is None:
                col.insert_one_sync(
                    {
                        "_id": f"gbl_{tid}",
                        "target_id": tid,
                        "name": str(entry["name"]),
                        "owner": str(entry.get("owner", "")),
                        "kind": str(entry.get("kind", "bot")),
                        "reason": str(entry.get("reason", "Bot/app maliciosa")),
                        "builtin": True,
                        "added_by": 0,
                        "added_at": now,
                    }
                )

    def collection(self, name: str) -> SecurityCollection:
        col = self._collections.get(name)
        if col is None:
            col = SecurityCollection(self, name)
            self._collections[name] = col
        return col

    def __getitem__(self, name: str) -> SecurityCollection:
        return self.collection(name)

    def _all_docs_sync(self, collection: str) -> list[tuple[str, dict[str, Any]]]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT doc_id, payload FROM sec_documents WHERE collection = ?",
                (collection,),
            )
            return [(row[0], _loads(row[1])) for row in cur.fetchall()]

    def _put_doc_sync(self, collection: str, doc_id: str, doc: dict[str, Any]) -> None:
        raw = _dumps(doc)
        self._conn.execute(
            """
            INSERT INTO sec_documents (collection, doc_id, payload)
            VALUES (?, ?, ?)
            ON CONFLICT(collection, doc_id) DO UPDATE SET payload = excluded.payload
            """,
            (collection, doc_id, raw),
        )
        self._conn.commit()

    def _del_doc_sync(self, collection: str, doc_id: str) -> None:
        self._conn.execute(
            "DELETE FROM sec_documents WHERE collection = ? AND doc_id = ?",
            (collection, doc_id),
        )
        self._conn.commit()

    def _drop_collection_sync(self, collection: str) -> None:
        self._conn.execute("DELETE FROM sec_documents WHERE collection = ?", (collection,))
        self._conn.commit()

    def list_collection_names_sync(self) -> list[str]:
        with self._lock:
            cur = self._conn.execute("SELECT DISTINCT collection FROM sec_documents")
            return [row[0] for row in cur.fetchall()]

    async def list_collection_names(self) -> list[str]:
        return self.list_collection_names_sync()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "SecurityDB":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # Standard collection properties for convenience across security modules
    @property
    def antinuke_servers(self) -> SecurityCollection:
        return self.collection("antinuke_servers")

    @property
    def antinuke_settings(self) -> SecurityCollection:
        return self.collection("antinuke_settings")

    @property
    def antinuke_whitelist(self) -> SecurityCollection:
        return self.collection("antinuke_whitelist")

    @property
    def virtual_whitelist(self) -> SecurityCollection:
        return self.collection("virtual_whitelist")

    @property
    def trusted_users(self) -> SecurityCollection:
        return self.collection("trusted_users")

    @property
    def antinuke_logs(self) -> SecurityCollection:
        return self.collection("antinuke_logs")

    @property
    def antiraid(self) -> SecurityCollection:
        return self.collection("antiraid")

    @property
    def autoresponder(self) -> SecurityCollection:
        return self.collection("autoresponder")

    @property
    def autoroles(self) -> SecurityCollection:
        return self.collection("autoroles")

    @property
    def fakeperms(self) -> SecurityCollection:
        return self.collection("fakeperms")

    @property
    def filter_settings(self) -> SecurityCollection:
        return self.collection("filter_settings")

    @property
    def verification_settings(self) -> SecurityCollection:
        return self.collection("verification_settings")

    @property
    def logging(self) -> SecurityCollection:
        return self.collection("logging")

    @property
    def skeleton_snapshots(self) -> SecurityCollection:
        return self.collection("skeleton_snapshots")

    @property
    def warnings(self) -> SecurityCollection:
        return self.collection("warnings")

    @property
    def modlogs(self) -> SecurityCollection:
        return self.collection("modlogs")

    @property
    def modlog_counters(self) -> SecurityCollection:
        return self.collection("modlog_counters")

    @property
    def quarantine(self) -> SecurityCollection:
        return self.collection("quarantine")

    @property
    def blacklist(self) -> SecurityCollection:
        return self.collection("blacklist")

    @property
    def global_blacklist(self) -> SecurityCollection:
        return self.collection("global_blacklist")

    @property
    def global_blacklist_exempt(self) -> SecurityCollection:
        return self.collection("global_blacklist_exempt")

    @property
    def global_blacklist_strikes(self) -> SecurityCollection:
        return self.collection("global_blacklist_strikes")

    async def get_global_blacklist_entry(self, target_id: int) -> Optional[dict[str, Any]]:
        try:
            tid = int(target_id)
        except (TypeError, ValueError):
            return None
        return await self.global_blacklist.find_one({"target_id": tid})

    async def is_globally_blacklisted(self, target_id: int) -> bool:
        return (await self.get_global_blacklist_entry(target_id)) is not None

    async def is_global_blacklist_exempt(self, target_id: int) -> bool:
        try:
            tid = int(target_id)
        except (TypeError, ValueError):
            return True
        if tid in SAFE_AUTO_BLACKLIST_IDS:
            return True
        return (await self.global_blacklist_exempt.find_one({"target_id": tid})) is not None

    async def add_global_blacklist(
        self,
        target_id: int,
        *,
        name: str = "",
        reason: str = "Bot/app maliciosa",
        kind: str = "bot",
        owner: str = "",
        added_by: int = 0,
        auto_detected: bool = False,
        source_guild_id: Optional[int] = None,
        source_guild_name: str = "",
    ) -> dict[str, Any]:
        tid = int(target_id)
        if not auto_detected:
            await self.global_blacklist_exempt.delete_one({"target_id": tid})
        doc = {
            "target_id": tid,
            "name": str(name or f"ID {tid}").strip()[:100],
            "owner": str(owner or "").strip()[:80],
            "kind": str(kind or "bot").strip().lower()[:32],
            "reason": str(reason or "Bot/app maliciosa").strip()[:300],
            "auto_detected": bool(auto_detected),
            "source_guild_id": int(source_guild_id) if source_guild_id is not None else None,
            "source_guild_name": str(source_guild_name or "").strip()[:100],
            "added_by": int(added_by or 0),
            "added_at": datetime.now(timezone.utc),
        }
        await self.global_blacklist.update_one(
            {"target_id": tid},
            {"$set": doc, "$setOnInsert": {"builtin": False}},
            upsert=True,
        )
        return await self.global_blacklist.find_one({"target_id": tid}) or doc

    async def auto_add_global_blacklist(
        self,
        target_id: int,
        *,
        name: str = "",
        reason: str = "Actividad maliciosa detectada automáticamente",
        kind: str = "bot",
        source_guild_id: Optional[int] = None,
        source_guild_name: str = "",
    ) -> tuple[bool, Optional[dict[str, Any]]]:
        """Auto-add a newly discovered malicious bot or User App to the global blacklist.

        Returns `(newly_added, entry_doc)`. Skips exempt/safe IDs and existing entries.
        """
        try:
            tid = int(target_id)
        except (TypeError, ValueError):
            return False, None
        if tid <= 0:
            return False, None
        existing = await self.get_global_blacklist_entry(tid)
        if existing is not None:
            return False, existing
        if await self.is_global_blacklist_exempt(tid):
            return False, None
        doc = await self.add_global_blacklist(
            tid,
            name=name or f"App/Bot {tid}",
            reason=reason,
            kind=kind,
            owner="Auto-detectado",
            added_by=0,
            auto_detected=True,
            source_guild_id=source_guild_id,
            source_guild_name=source_guild_name,
        )
        return True, doc

    async def record_suspicious_bot_strike(
        self,
        target_id: int,
        guild_id: int,
        *,
        name: str = "",
    ) -> tuple[int, int]:
        """Track suspicious unverified bot kicks across guilds. Returns `(distinct_guilds, total_strikes)`."""
        tid = int(target_id)
        gid = int(guild_id)
        now = datetime.now(timezone.utc)
        existing = await self.global_blacklist_strikes.find_one({"target_id": tid})
        guilds = set(int(g) for g in ((existing or {}).get("guild_ids") or []))
        guilds.add(gid)
        strikes = int((existing or {}).get("strikes", 0)) + 1
        await self.global_blacklist_strikes.update_one(
            {"target_id": tid},
            {
                "$set": {
                    "target_id": tid,
                    "name": str(name or (existing or {}).get("name") or f"Bot {tid}")[:100],
                    "guild_ids": sorted(guilds),
                    "strikes": strikes,
                    "updated_at": now,
                },
                "$setOnInsert": {"created_at": now},
            },
            upsert=True,
        )
        return len(guilds), strikes

    async def remove_global_blacklist(self, target_id: int, *, mark_exempt: bool = True) -> bool:
        tid = int(target_id)
        res = await self.global_blacklist.delete_one({"target_id": tid})
        if res.deleted_count > 0 and mark_exempt:
            await self.global_blacklist_exempt.update_one(
                {"target_id": tid},
                {"$set": {"target_id": tid, "exempted_at": datetime.now(timezone.utc)}},
                upsert=True,
            )
        return res.deleted_count > 0

    async def list_global_blacklist(self) -> list[dict[str, Any]]:
        return await self.global_blacklist.find({}).sort("target_id", 1).to_list(None)


def _json_serializer(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return obj.isoformat()
    if hasattr(obj, "__str__"):
        return str(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


class MemoryCache:
    """Pure in-memory cache with KV+TTL, Sets, and ZSet sliding windows (no Redis required)."""

    PREFIX_GUILD = "sec:guild:"
    PREFIX_ANTINUKE = "sec:antinuke:"
    PREFIX_ANTIRAID = "sec:antiraid:"
    PREFIX_COOLDOWN = "sec:cooldown:"

    DEFAULT_TTL = 3600

    def __init__(self) -> None:
        self._kv: dict[str, tuple[str, Optional[float]]] = {}
        self._sets: dict[str, tuple[set[str], Optional[float]]] = {}
        self._zsets: dict[str, tuple[dict[str, float], Optional[float]]] = {}

    # ---------- KV with TTL ----------

    def get_sync(self, key: str) -> Optional[str]:
        item = self._kv.get(key)
        if item is None:
            return None
        val, exp = item
        if exp is not None and time.monotonic() >= exp:
            self._kv.pop(key, None)
            return None
        return val

    def set_sync(self, key: str, value: Union[str, int, float], ttl: Optional[float] = None) -> bool:
        exp = (time.monotonic() + float(ttl)) if ttl is not None and ttl > 0 else None
        self._kv[key] = (str(value), exp)
        return True

    def delete_sync(self, key: str) -> bool:
        existed = key in self._kv or key in self._sets or key in self._zsets
        self._kv.pop(key, None)
        self._sets.pop(key, None)
        self._zsets.pop(key, None)
        return existed

    def exists_sync(self, key: str) -> bool:
        if self.get_sync(key) is not None:
            return True
        if self._get_set_entry(key) is not None:
            return True
        if self._get_zset_entry(key) is not None:
            return True
        return False

    def incr_sync(self, key: str, amount: int = 1, ttl: Optional[float] = None) -> int:
        now = time.monotonic()
        item = self._kv.get(key)
        exp: Optional[float] = None
        cur = 0
        if item is not None:
            raw_val, cur_exp = item
            if cur_exp is None or now < cur_exp:
                try:
                    cur = int(raw_val)
                except ValueError:
                    cur = 0
                exp = cur_exp
        if exp is None and ttl is not None and ttl > 0:
            exp = now + float(ttl)
        new_val = cur + int(amount)
        self._kv[key] = (str(new_val), exp)
        return new_val

    async def get(self, key: str) -> Optional[str]:
        return self.get_sync(key)

    async def set(self, key: str, value: Union[str, int, float], ttl: Optional[float] = None) -> bool:
        return self.set_sync(key, value, ttl=ttl)

    async def delete(self, key: str) -> bool:
        return self.delete_sync(key)

    async def exists(self, key: str) -> bool:
        return self.exists_sync(key)

    async def incr(self, key: str, amount: int = 1, ttl: Optional[float] = None) -> int:
        return self.incr_sync(key, amount=amount, ttl=ttl)

    async def get_json(self, key: str) -> Optional[Any]:
        raw = self.get_sync(key)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return None

    async def set_json(self, key: str, value: Any, ttl: Optional[float] = None) -> bool:
        try:
            encoded = json.dumps(value, default=_json_serializer, ensure_ascii=False)
        except (TypeError, ValueError):
            return False
        return self.set_sync(key, encoded, ttl=ttl)

    # ---------- Sets ----------

    def _get_set_entry(self, key: str) -> Optional[set[str]]:
        entry = self._sets.get(key)
        if entry is None:
            return None
        members, exp = entry
        if exp is not None and time.monotonic() >= exp:
            self._sets.pop(key, None)
            return None
        return members

    def sadd_sync(self, key: str, *values: Any, ttl: Optional[float] = None) -> int:
        members = self._get_set_entry(key)
        exp: Optional[float] = self._sets[key][1] if members is not None else None
        if members is None:
            members = set()
        before = len(members)
        for v in values:
            members.add(str(v))
        if ttl is not None and ttl > 0:
            exp = time.monotonic() + float(ttl)
        self._sets[key] = (members, exp)
        return len(members) - before

    def srem_sync(self, key: str, *values: Any) -> int:
        members = self._get_set_entry(key)
        if members is None:
            return 0
        before = len(members)
        for v in values:
            members.discard(str(v))
        if not members:
            self._sets.pop(key, None)
        return before - len(members)

    def sismember_sync(self, key: str, value: Any) -> bool:
        members = self._get_set_entry(key)
        return members is not None and str(value) in members

    def smembers_sync(self, key: str) -> set[str]:
        members = self._get_set_entry(key)
        return set(members) if members is not None else set()

    async def sadd(self, key: str, *values: Any, ttl: Optional[float] = None) -> int:
        return self.sadd_sync(key, *values, ttl=ttl)

    async def srem(self, key: str, *values: Any) -> int:
        return self.srem_sync(key, *values)

    async def sismember(self, key: str, value: Any) -> bool:
        return self.sismember_sync(key, value)

    async def smembers(self, key: str) -> set[str]:
        return self.smembers_sync(key)

    # ---------- Sorted Sets (ZSet sliding windows) ----------

    def _get_zset_entry(self, key: str) -> Optional[dict[str, float]]:
        entry = self._zsets.get(key)
        if entry is None:
            return None
        zmap, exp = entry
        if exp is not None and time.monotonic() >= exp:
            self._zsets.pop(key, None)
            return None
        return zmap

    def zadd_sync(
        self,
        key: str,
        member: Union[str, int, dict[Any, float]],
        score: Optional[float] = None,
        ttl: Optional[float] = None,
    ) -> int:
        zmap = self._get_zset_entry(key)
        exp: Optional[float] = self._zsets[key][1] if zmap is not None else None
        if zmap is None:
            zmap = {}
        added = 0
        if isinstance(member, dict):
            for m, sc in member.items():
                ms = str(m)
                if ms not in zmap:
                    added += 1
                zmap[ms] = float(sc)
        else:
            ms = str(member)
            if ms not in zmap:
                added += 1
            zmap[ms] = float(time.time() if score is None else score)
        if ttl is not None and ttl > 0:
            exp = time.monotonic() + float(ttl)
        self._zsets[key] = (zmap, exp)
        return added

    def zrangebyscore_sync(
        self,
        key: str,
        min_score: float,
        max_score: float = float("inf"),
    ) -> list[str]:
        zmap = self._get_zset_entry(key)
        if not zmap:
            return []
        matched = [(sc, m) for m, sc in zmap.items() if min_score <= sc <= max_score]
        matched.sort(key=lambda item: (item[0], item[1]))
        return [m for _, m in matched]

    def zremrangebyscore_sync(self, key: str, min_score: float, max_score: float) -> int:
        zmap = self._get_zset_entry(key)
        if not zmap:
            return 0
        to_remove = [m for m, sc in zmap.items() if min_score <= sc <= max_score]
        for m in to_remove:
            zmap.pop(m, None)
        if not zmap:
            self._zsets.pop(key, None)
        return len(to_remove)

    def zcard_sync(self, key: str) -> int:
        zmap = self._get_zset_entry(key)
        return len(zmap) if zmap else 0

    def zwindow_add_sync(
        self,
        key: str,
        member: Any,
        window_seconds: float,
        *,
        now: Optional[float] = None,
    ) -> list[str]:
        ts = time.time() if now is None else float(now)
        self.zadd_sync(key, str(member), score=ts, ttl=max(window_seconds * 2, 60.0))
        cutoff = ts - float(window_seconds)
        self.zremrangebyscore_sync(key, float("-inf"), cutoff - 1e-9)
        return self.zrangebyscore_sync(key, cutoff, float("inf"))

    def zwindow_count_sync(
        self,
        key: str,
        window_seconds: float,
        *,
        now: Optional[float] = None,
    ) -> int:
        ts = time.time() if now is None else float(now)
        cutoff = ts - float(window_seconds)
        self.zremrangebyscore_sync(key, float("-inf"), cutoff - 1e-9)
        return len(self.zrangebyscore_sync(key, cutoff, float("inf")))

    async def zadd(
        self,
        key: str,
        member: Union[str, int, dict[Any, float]],
        score: Optional[float] = None,
        ttl: Optional[float] = None,
    ) -> int:
        return self.zadd_sync(key, member, score=score, ttl=ttl)

    async def zrangebyscore(
        self,
        key: str,
        min_score: float,
        max_score: float = float("inf"),
    ) -> list[str]:
        return self.zrangebyscore_sync(key, min_score, max_score)

    async def zremrangebyscore(self, key: str, min_score: float, max_score: float) -> int:
        return self.zremrangebyscore_sync(key, min_score, max_score)

    async def zcard(self, key: str) -> int:
        return self.zcard_sync(key)

    async def zwindow_add(
        self,
        key: str,
        member: Any,
        window_seconds: float,
        *,
        now: Optional[float] = None,
    ) -> list[str]:
        return self.zwindow_add_sync(key, member, window_seconds, now=now)

    async def zwindow_count(
        self,
        key: str,
        window_seconds: float,
        *,
        now: Optional[float] = None,
    ) -> int:
        return self.zwindow_count_sync(key, window_seconds, now=now)

    # ---------- Domain security helpers ----------

    async def increment_action_count(
        self,
        guild_id: int,
        user_id: int,
        action: str,
        *,
        window_seconds: float = 30.0,
    ) -> int:
        key = f"{self.PREFIX_ANTINUKE}count:{guild_id}:{user_id}:{action}"
        return self.incr_sync(key, amount=1, ttl=window_seconds)

    async def antiraid_add_join(
        self,
        guild_id: int,
        member_id: int,
        *,
        ttl: float = 60.0,
        now: Optional[float] = None,
    ) -> int:
        key = f"{self.PREFIX_ANTIRAID}joins:{guild_id}"
        self.zadd_sync(key, str(member_id), score=time.time() if now is None else now, ttl=ttl)
        return self.zcard_sync(key)

    async def antiraid_get_recent_joins(
        self,
        guild_id: int,
        timeframe: float,
        *,
        now: Optional[float] = None,
    ) -> list[int]:
        key = f"{self.PREFIX_ANTIRAID}joins:{guild_id}"
        ts = time.time() if now is None else float(now)
        members = self.zrangebyscore_sync(key, ts - float(timeframe), float("inf"))
        return [int(m) for m in members if m.isdigit()]

    async def antiraid_clear_joins(self, guild_id: int) -> bool:
        return self.delete_sync(f"{self.PREFIX_ANTIRAID}joins:{guild_id}")

    async def antiraid_set_raid_mode(self, guild_id: int, duration: float = 60.0) -> bool:
        return self.set_sync(f"{self.PREFIX_ANTIRAID}raidmode:{guild_id}", "1", ttl=duration)

    async def antiraid_is_raid_mode(self, guild_id: int) -> bool:
        return self.get_sync(f"{self.PREFIX_ANTIRAID}raidmode:{guild_id}") is not None

    def purge_expired(self) -> int:
        now = time.monotonic()
        removed = 0
        for store in (self._kv, self._sets, self._zsets):
            expired_keys = [k for k, (_, exp) in store.items() if exp is not None and now >= exp]
            for k in expired_keys:
                store.pop(k, None)
                removed += 1
        return removed

    def clear(self) -> None:
        self._kv.clear()
        self._sets.clear()
        self._zsets.clear()
