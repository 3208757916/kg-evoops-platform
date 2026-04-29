import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.core.config import DB_PATH
from app.core.security import hash_password
from app.utils import dumps, loads, now, uid


class Database:
    def __init__(self, path: str = DB_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.init_schema()
        self.seed()

    def init_schema(self) -> None:
        self.conn.executescript("""
        PRAGMA foreign_keys = ON;

        CREATE TABLE IF NOT EXISTS user (
            id TEXT PRIMARY KEY,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'admin',
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS workspace (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT DEFAULT '',
            owner_id TEXT,
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS source_document (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            title TEXT NOT NULL,
            source_type TEXT NOT NULL,
            content TEXT NOT NULL,
            reliability REAL DEFAULT 0.8,
            status TEXT DEFAULT 'active',
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS source_block (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            source_id TEXT NOT NULL,
            block_index INTEGER,
            block_type TEXT DEFAULT 'text',
            text TEXT NOT NULL,
            position TEXT DEFAULT '',
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS claim (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            source_id TEXT,
            block_id TEXT,
            claim_type TEXT NOT NULL,
            subject TEXT DEFAULT '',
            predicate TEXT DEFAULT '',
            object TEXT DEFAULT '',
            process TEXT DEFAULT '',
            condition TEXT DEFAULT '',
            products_json TEXT DEFAULT '[]',
            raw_text TEXT NOT NULL,
            evidence_span TEXT DEFAULT '',
            evidence_level TEXT DEFAULT 'unbound',
            status TEXT DEFAULT 'extracted',
            extractor TEXT DEFAULT 'rule',
            confidence REAL DEFAULT 0.7,
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS claim_evidence (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            claim_id TEXT NOT NULL,
            source_id TEXT,
            block_id TEXT,
            evidence_span TEXT NOT NULL,
            evidence_level TEXT NOT NULL,
            similarity REAL DEFAULT 1.0,
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS entity (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            canonical_name TEXT NOT NULL,
            entity_type TEXT DEFAULT '实验概念',
            description TEXT DEFAULT '',
            source_claim_id TEXT,
            status TEXT DEFAULT 'active',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            UNIQUE(workspace_id, canonical_name)
        );

        CREATE TABLE IF NOT EXISTS entity_alias (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            alias TEXT NOT NULL,
            confidence REAL DEFAULT 0.9,
            source_claim_id TEXT,
            created_at REAL NOT NULL,
            UNIQUE(workspace_id, alias)
        );

        CREATE TABLE IF NOT EXISTS relation (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            subject_entity TEXT NOT NULL,
            predicate TEXT NOT NULL,
            object_entity TEXT NOT NULL,
            evidence_id TEXT,
            source_claim_id TEXT,
            confidence REAL DEFAULT 0.8,
            status TEXT DEFAULT 'active',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS description (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            entity_name TEXT NOT NULL,
            description TEXT NOT NULL,
            evidence_id TEXT,
            source_claim_id TEXT,
            status TEXT DEFAULT 'active',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS schema_relation_type (
            id TEXT PRIMARY KEY,
            workspace_id TEXT,
            name TEXT NOT NULL,
            domain_hint TEXT DEFAULT '',
            range_hint TEXT DEFAULT '',
            status TEXT DEFAULT 'active',
            UNIQUE(workspace_id, name)
        );

        CREATE TABLE IF NOT EXISTS claim_triple_mapping (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            claim_id TEXT NOT NULL,
            subject TEXT NOT NULL,
            predicate TEXT NOT NULL,
            object TEXT NOT NULL,
            schema_valid INTEGER DEFAULT 1,
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS conflict_group (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            conflict_type TEXT NOT NULL,
            title TEXT NOT NULL,
            status TEXT DEFAULT 'open',
            severity TEXT DEFAULT 'medium',
            summary TEXT DEFAULT '',
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS conflict_item (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            group_id TEXT NOT NULL,
            claim_id TEXT,
            relation_id TEXT,
            role TEXT NOT NULL,
            detail TEXT DEFAULT '',
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS trust_score (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            claim_id TEXT NOT NULL,
            evidence_score REAL DEFAULT 0,
            source_score REAL DEFAULT 0,
            schema_score REAL DEFAULT 0,
            consistency_score REAL DEFAULT 0,
            structure_score REAL DEFAULT 0,
            final_score REAL DEFAULT 0,
            risk_level TEXT DEFAULT 'medium',
            auto_apply_allowed INTEGER DEFAULT 0,
            rationale TEXT DEFAULT '',
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS patch (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            claim_id TEXT,
            action TEXT NOT NULL,
            target_type TEXT NOT NULL,
            target_key TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            before_json TEXT DEFAULT '{}',
            trust_score REAL DEFAULT 0,
            risk_level TEXT DEFAULT 'medium',
            impact_json TEXT DEFAULT '{}',
            status TEXT DEFAULT 'pending',
            policy TEXT DEFAULT 'human_review',
            rationale TEXT DEFAULT '',
            created_at REAL NOT NULL,
            applied_at REAL
        );

        CREATE TABLE IF NOT EXISTS version (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            parent_version_id TEXT,
            version_no INTEGER NOT NULL,
            name TEXT NOT NULL,
            before_snapshot_json TEXT DEFAULT '{}',
            after_snapshot_json TEXT DEFAULT '{}',
            patch_ids_json TEXT DEFAULT '[]',
            created_by TEXT,
            created_at REAL NOT NULL,
            note TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS rollback_record (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            from_version_id TEXT,
            to_version_id TEXT,
            reason TEXT DEFAULT '',
            created_by TEXT,
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS audit_log (
            id TEXT PRIMARY KEY,
            workspace_id TEXT,
            user_id TEXT,
            action TEXT NOT NULL,
            target_type TEXT DEFAULT '',
            target_id TEXT DEFAULT '',
            detail_json TEXT DEFAULT '{}',
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS quality_report (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            metrics_json TEXT NOT NULL,
            markdown TEXT NOT NULL,
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS task_job (
            id TEXT PRIMARY KEY,
            workspace_id TEXT,
            job_type TEXT NOT NULL,
            status TEXT DEFAULT 'success',
            progress REAL DEFAULT 1.0,
            result_json TEXT DEFAULT '{}',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );
        """)
        self.conn.commit()

    def seed(self) -> None:
        row = self.one("SELECT id FROM user WHERE username=?", ("admin",))
        if not row:
            self.execute(
                "INSERT INTO user(id,username,password_hash,role,created_at) VALUES(?,?,?,?,?)",
                (uid("usr"), "admin", hash_password("admin123"), "admin", now()),
            )
        for rel in ["参与反应","生成","催化","包含","属于","用于","检验","检验方法","盛放","需要","组成","相关","反应生成"]:
            exists = self.one("SELECT id FROM schema_relation_type WHERE workspace_id IS NULL AND name=?", (rel,))
            if not exists:
                self.execute(
                    "INSERT INTO schema_relation_type(id,workspace_id,name,status) VALUES(?,?,?,?)",
                    (uid("schema"), None, rel, "active"),
                )

    def execute(self, sql: str, params: Tuple[Any, ...] = ()) -> sqlite3.Cursor:
        cur = self.conn.execute(sql, params)
        self.conn.commit()
        return cur

    def executemany(self, sql: str, seq: Iterable[Tuple[Any, ...]]) -> None:
        self.conn.executemany(sql, seq)
        self.conn.commit()

    def all(self, sql: str, params: Tuple[Any, ...] = ()) -> List[Dict[str, Any]]:
        return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params: Tuple[Any, ...] = ()) -> Optional[Dict[str, Any]]:
        row = self.conn.execute(sql, params).fetchone()
        return dict(row) if row else None

    def log(self, action: str, workspace_id: str = None, user_id: str = None, target_type: str = "", target_id: str = "", detail: Any = None) -> None:
        self.execute(
            "INSERT INTO audit_log(id,workspace_id,user_id,action,target_type,target_id,detail_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (uid("log"), workspace_id, user_id, action, target_type, target_id, dumps(detail or {}), now())
        )


db = Database()
