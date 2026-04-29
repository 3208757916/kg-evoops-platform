from typing import Any, Dict, List, Optional, Tuple
import re

from app.db import db
from app.utils import (
    clean_phrase,
    dedupe,
    dumps,
    guess_type,
    loads,
    normalize_name,
    normalize_predicate,
    now,
    pretty,
    read_csv_text,
    relation_key,
    sim,
    split_sentences,
    uid,
)
from app.services.llm import chat_json


ENTITY_COLS = ["name","entity","label","实体","实体名称","名称"]
TYPE_COLS = ["type","category","类型","类别"]
DESC_COLS = ["description","desc","描述","说明","definition"]
SUB_COLS = ["subject","head","source","主体","头实体","主语","s"]
PRE_COLS = ["predicate","relation","rel","关系","谓词","p"]
OBJ_COLS = ["object","tail","target","客体","尾实体","宾语","o"]
EVI_COLS = ["evidence","证据","依据","source_text"]
CONF_COLS = ["confidence","score","置信度"]


def col(row: Dict[str, str], candidates: List[str]) -> str:
    lower = {k.lower(): k for k in row}
    for c in candidates:
        if c.lower() in lower:
            return lower[c.lower()]
    return ""


class KGEvoOpsService:
    # ---------- workspace/auth ----------
    def create_workspace(self, name: str, description: str, owner_id: str) -> Dict[str, Any]:
        wid = uid("ws")
        db.execute(
            "INSERT INTO workspace(id,name,description,owner_id,created_at) VALUES(?,?,?,?,?)",
            (wid, name, description or "", owner_id, now())
        )
        self._create_version(wid, "v0 empty workspace", {}, self.snapshot(wid), [], owner_id, "初始化空工作区")
        db.log("create_workspace", wid, owner_id, "workspace", wid, {"name": name})
        return self.workspace(wid)

    def workspace(self, wid: str) -> Dict[str, Any]:
        row = db.one("SELECT * FROM workspace WHERE id=?", (wid,))
        if not row:
            raise ValueError("workspace not found")
        return row

    def list_workspaces(self, user_id: str) -> List[Dict[str, Any]]:
        return db.all("SELECT * FROM workspace ORDER BY created_at DESC")

    # ---------- ingestion ----------
    def ingest_source(self, wid: str, title: str, source_type: str, content: str, reliability: float = 0.8) -> Dict[str, Any]:
        self.workspace(wid)
        sid = uid("src")
        db.execute(
            "INSERT INTO source_document(id,workspace_id,title,source_type,content,reliability,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (sid, wid, title or "untitled", source_type or "text", content or "", reliability, "active", now())
        )
        blocks = self._parse_blocks(wid, sid, content)
        db.log("ingest_source", wid, target_type="source", target_id=sid, detail={"title": title, "blocks": len(blocks)})
        return {"source_id": sid, "blocks": blocks}

    def _parse_blocks(self, wid: str, sid: str, content: str) -> List[Dict[str, Any]]:
        # Split by paragraph first, then sentences.
        raw_blocks = []
        for pidx, para in enumerate(re.split(r"\n\s*\n", content or "")):
            para = para.strip()
            if not para:
                continue
            sents = split_sentences(para)
            if len(sents) <= 1:
                raw_blocks.append(("paragraph", para, f"paragraph={pidx+1}"))
            else:
                for sidx, sent in enumerate(sents):
                    raw_blocks.append(("sentence", sent, f"paragraph={pidx+1},sentence={sidx+1}"))

        out = []
        for idx, (bt, text, pos) in enumerate(raw_blocks):
            bid = uid("blk")
            db.execute(
                "INSERT INTO source_block(id,workspace_id,source_id,block_index,block_type,text,position,created_at) VALUES(?,?,?,?,?,?,?,?)",
                (bid, wid, sid, idx, bt, text, pos, now())
            )
            out.append({"id": bid, "text": text, "position": pos, "block_type": bt})
        return out

    def import_old_kg(self, wid: str, entities_csv: str = "", relations_csv: str = "", descriptions_csv: str = "", user_id: str = "") -> Dict[str, Any]:
        self.workspace(wid)
        before = self.snapshot(wid)
        ent_count = rel_count = desc_count = 0

        for row in read_csv_text(entities_csv):
            name_c, type_c, desc_c = col(row, ENTITY_COLS), col(row, TYPE_COLS), col(row, DESC_COLS)
            name = normalize_name(row.get(name_c, "")) if name_c else ""
            if not name:
                continue
            self.ensure_entity(wid, name, row.get(type_c, "实验概念") if type_c else "实验概念", row.get(desc_c, "") if desc_c else "", None)
            ent_count += 1

        for row in read_csv_text(relations_csv):
            sc, pc, oc = col(row, SUB_COLS), col(row, PRE_COLS), col(row, OBJ_COLS)
            if not (sc and pc and oc):
                continue
            s, p, o = normalize_name(row.get(sc)), normalize_predicate(row.get(pc)), normalize_name(row.get(oc))
            if not (s and p and o):
                continue
            evc, cfc = col(row, EVI_COLS), col(row, CONF_COLS)
            conf = 0.8
            try:
                conf = float(row.get(cfc, "0.8")) if cfc else 0.8
            except Exception:
                pass
            self.ensure_entity(wid, s, guess_type(s), "", None)
            self.ensure_entity(wid, o, guess_type(o), "", None)
            self.add_relation(wid, s, p, o, conf, None, None)
            rel_count += 1

        for row in read_csv_text(descriptions_csv):
            ec, dc = col(row, ENTITY_COLS), col(row, DESC_COLS)
            if not (ec and dc):
                continue
            ent, desc = normalize_name(row.get(ec)), row.get(dc, "").strip()
            if ent and desc:
                self.ensure_entity(wid, ent, guess_type(ent), desc, None)
                self.add_description(wid, ent, desc, None, None)
                desc_count += 1

        after = self.snapshot(wid)
        vid = self._create_version(wid, "import old KG", before, after, [], user_id, "导入旧知识图谱")
        db.log("import_old_kg", wid, user_id, "version", vid, {"entities": ent_count, "relations": rel_count, "descriptions": desc_count})
        self.generate_quality_report(wid)
        return {"entities": ent_count, "relations": rel_count, "descriptions": desc_count, "version_id": vid}

    # ---------- pipeline ----------
    def run_pipeline(self, wid: str, source_id: str, user_id: str = "") -> Dict[str, Any]:
        self.workspace(wid)
        source = db.one("SELECT * FROM source_document WHERE id=? AND workspace_id=?", (source_id, wid))
        if not source:
            raise ValueError("source not found")
        if source["status"] != "active":
            raise ValueError("source is not active")

        blocks = db.all("SELECT * FROM source_block WHERE source_id=? ORDER BY block_index", (source_id,))
        claim_ids = []
        for block in blocks:
            claim_ids.extend(self.extract_claims_from_block(wid, source, block))

        evidence_count = self.bind_evidence(wid, claim_ids)
        mappings = self.resolve_and_map_claims(wid, claim_ids)
        conflict_count = self.detect_conflicts(wid, claim_ids)
        scored = self.score_claims(wid, claim_ids, source)
        patch_ids = self.generate_patches(wid, claim_ids)
        self.compute_patch_impacts(wid, patch_ids)
        quality = self.generate_quality_report(wid)

        job_id = uid("job")
        result = {
            "claims": len(claim_ids),
            "evidence": evidence_count,
            "mappings": mappings,
            "conflicts": conflict_count,
            "scores": scored,
            "patches": len(patch_ids),
            "quality_report_id": quality["id"],
        }
        db.execute(
            "INSERT INTO task_job(id,workspace_id,job_type,status,progress,result_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (job_id, wid, "source_pipeline", "success", 1.0, dumps(result), now(), now())
        )
        db.log("run_pipeline", wid, user_id, "source", source_id, result)
        return {"job_id": job_id, **result}

    def extract_claims_from_block(self, wid: str, source: Dict[str, Any], block: Dict[str, Any]) -> List[str]:
        text = block["text"]
        claims = []
        llm_obj = chat_json(
            "你是实验知识图谱Claim抽取Agent，只输出JSON。",
            f"""从文本抽取实验知识Claim。输出：{{"claims":[{{"claim_type":"reaction_process/relation/entity_description","subject":"","predicate":"","object":"","process":"","condition":"","products":[],"raw_text":"","evidence_span":"","confidence":0.0}}]}}
文本：{text}"""
        )
        if llm_obj and isinstance(llm_obj.get("claims"), list):
            for c in llm_obj["claims"]:
                cid = self._insert_claim(wid, source["id"], block["id"], c, extractor="llm")
                if cid:
                    claims.append(cid)
            if claims:
                return claims

        # Rule extractor: reaction with catalyst and products
        sent = text
        m = re.search(r"(.+?)在(.+?)催化下(.+?)(?:生成|产生)(.+)", sent)
        if m:
            subject, condition, process_text, products = m.groups()
            process = clean_phrase(subject) + "分解反应" if "分解" in process_text else clean_phrase(subject) + "反应"
            c = {
                "claim_type": "reaction_process",
                "subject": clean_phrase(subject),
                "process": process,
                "condition": clean_phrase(condition) + "催化",
                "products": [clean_phrase(x) for x in re.split(r"[和、,，]", products) if clean_phrase(x)],
                "raw_text": sent,
                "evidence_span": sent,
                "confidence": 0.82,
            }
            cid = self._insert_claim(wid, source["id"], block["id"], c, "rule")
            if cid:
                claims.append(cid)

        # relation patterns
        patterns = [
            (r"(.+?)反应生成(.+)", "反应生成"),
            (r"(.+?)分解生成(.+)", "生成"),
            (r"(.+?)生成(.+)", "生成"),
            (r"(.+?)催化(.+)", "催化"),
            (r"(.+?)用于(.+)", "用于"),
            (r"(.+?)可以用(.+?)检验", "检验方法"),
            (r"(.+?)用(.+?)检验", "检验方法"),
            (r"(.+?)检验(.+)", "检验"),
            (r"(.+?)盛放(.+)", "盛放"),
            (r"(.+?)包含(.+)", "包含"),
            (r"(.+?)包括(.+)", "包含"),
            (r"(.+?)属于(.+)", "属于"),
            (r"(.+?)需要(.+)", "需要"),
        ]
        for pat, pred in patterns:
            m = re.search(pat, sent)
            if not m:
                continue
            s, o = clean_phrase(m.group(1)), m.group(2)
            objs = re.split(r"[和、,，]", o) if pred in {"生成","反应生成","包含"} else [o]
            for obj in objs:
                obj = clean_phrase(obj)
                if not (s and obj) or s == obj:
                    continue
                c = {"claim_type": "relation", "subject": s, "predicate": pred, "object": obj, "raw_text": sent, "evidence_span": sent, "confidence": 0.72}
                cid = self._insert_claim(wid, source["id"], block["id"], c, "rule")
                if cid:
                    claims.append(cid)

        # description patterns
        m = re.search(r"(.+?)是(?:一种|一个|一类)?(.+)", sent)
        if m:
            ent, desc = clean_phrase(m.group(1)), sent
            if ent:
                c = {"claim_type": "entity_description", "subject": ent, "predicate": "描述", "object": desc, "raw_text": sent, "evidence_span": sent, "confidence": 0.70}
                cid = self._insert_claim(wid, source["id"], block["id"], c, "rule")
                if cid:
                    claims.append(cid)

        # fallback: if no claims but sentence has known entities and relation words, create weak claim?
        return list(dict.fromkeys(claims))

    def _insert_claim(self, wid: str, sid: str, bid: str, c: Dict[str, Any], extractor: str) -> Optional[str]:
        ctype = c.get("claim_type") or "relation"
        subject = normalize_name(c.get("subject", ""))
        predicate = normalize_predicate(c.get("predicate", ""))
        obj = normalize_name(c.get("object", ""))
        process = normalize_name(c.get("process", ""))
        condition = normalize_name(c.get("condition", ""))
        products = c.get("products", []) or []
        raw = c.get("raw_text") or c.get("evidence_span") or ""
        ev = c.get("evidence_span") or raw
        if not raw or (not subject and not process):
            return None
        cid = uid("claim")
        db.execute(
            """INSERT INTO claim(id,workspace_id,source_id,block_id,claim_type,subject,predicate,object,process,condition,products_json,raw_text,evidence_span,evidence_level,status,extractor,confidence,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (cid, wid, sid, bid, ctype, subject, predicate, obj, process, condition, dumps(products), raw, ev, "unbound", "extracted", extractor, float(c.get("confidence", 0.7) or 0.7), now())
        )
        return cid

    def bind_evidence(self, wid: str, claim_ids: List[str]) -> int:
        count = 0
        for cid in claim_ids:
            c = db.one("SELECT * FROM claim WHERE id=?", (cid,))
            if not c:
                continue
            ev = c["evidence_span"] or c["raw_text"]
            level = "strong_evidence" if ev and ev in c["raw_text"] else "partial_evidence" if ev else "no_evidence"
            eid = uid("ev")
            db.execute(
                "INSERT INTO claim_evidence(id,workspace_id,claim_id,source_id,block_id,evidence_span,evidence_level,similarity,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (eid, wid, cid, c["source_id"], c["block_id"], ev, level, 1.0 if level == "strong_evidence" else 0.5, now())
            )
            db.execute("UPDATE claim SET evidence_level=?, status=? WHERE id=?", (level, "evidence_bound", cid))
            count += 1
        return count

    def resolve_entity(self, wid: str, mention: str) -> str:
        mention = normalize_name(mention)
        if not mention:
            return ""
        alias = db.one("SELECT e.canonical_name FROM entity_alias a JOIN entity e ON a.entity_id=e.id WHERE a.workspace_id=? AND a.alias=?", (wid, mention))
        if alias:
            return alias["canonical_name"]
        entities = db.all("SELECT canonical_name FROM entity WHERE workspace_id=? AND status='active'", (wid,))
        best, score = "", 0.0
        known_alias = {"双氧水":"过氧化氢", "H2O2":"过氧化氢", "O2":"氧气", "氧气气体":"氧气", "CO2":"二氧化碳"}
        if mention in known_alias:
            return known_alias[mention]
        for e in entities:
            s = sim(mention, e["canonical_name"])
            if s > score:
                best, score = e["canonical_name"], s
        return best if score >= 0.93 else mention

    def resolve_and_map_claims(self, wid: str, claim_ids: List[str]) -> int:
        n = 0
        for cid in claim_ids:
            c = db.one("SELECT * FROM claim WHERE id=?", (cid,))
            if not c:
                continue
            triples = []
            if c["claim_type"] == "reaction_process":
                subj = self.resolve_entity(wid, c["subject"])
                process = self.resolve_entity(wid, c["process"] or (subj + "反应"))
                products = loads(c["products_json"], [])
                if subj and process:
                    triples.append((subj, "参与反应", process))
                if c["condition"]:
                    catalyst = normalize_name(c["condition"].replace("催化", ""))
                    catalyst = self.resolve_entity(wid, catalyst)
                    if catalyst and process:
                        triples.append((catalyst, "催化", process))
                for p in products:
                    prod = self.resolve_entity(wid, p)
                    if process and prod:
                        triples.append((process, "生成", prod))
            elif c["claim_type"] == "entity_description":
                # mapping to description is handled by patch generation.
                subj = self.resolve_entity(wid, c["subject"])
                if subj:
                    triples.append((subj, "描述", c["object"]))
            else:
                s = self.resolve_entity(wid, c["subject"])
                o = self.resolve_entity(wid, c["object"])
                p = normalize_predicate(c["predicate"])
                if s and p and o:
                    triples.append((s, p, o))

            for s, p, o in dedupe([{"s": a, "p": b, "o": c} for a,b,c in triples], ["s","p","o"]):
                mid = uid("map")
                schema_valid = 0 if p == "相关" else 1
                db.execute(
                    "INSERT INTO claim_triple_mapping(id,workspace_id,claim_id,subject,predicate,object,schema_valid,created_at) VALUES(?,?,?,?,?,?,?,?)",
                    (mid, wid, cid, s, p, o, schema_valid, now())
                )
                n += 1
            db.execute("UPDATE claim SET status=? WHERE id=?", ("aligned", cid))
        return n

    def detect_conflicts(self, wid: str, claim_ids: List[str]) -> int:
        count = 0
        for cid in claim_ids:
            maps = db.all("SELECT * FROM claim_triple_mapping WHERE claim_id=?", (cid,))
            for m in maps:
                if m["predicate"] == "描述":
                    continue
                same = db.one("""SELECT * FROM relation WHERE workspace_id=? AND subject_entity=? AND predicate=? AND object_entity=? AND status='active'""",
                              (wid, m["subject"], m["predicate"], m["object"]))
                if same:
                    self._conflict(wid, "duplicate", "重复知识", "low", cid, same["id"], "新Claim与已有关系完全一致。")
                    count += 1
                    continue
                same_pair = db.all("""SELECT * FROM relation WHERE workspace_id=? AND subject_entity=? AND object_entity=? AND status='active'""",
                                   (wid, m["subject"], m["object"]))
                if same_pair:
                    for r in same_pair:
                        if r["predicate"] != m["predicate"]:
                            self._conflict(wid, "relation_type_conflict", "关系类型冲突", "high", cid, r["id"],
                                           f"同一实体对已有关系为 {r['predicate']}，新Claim建议 {m['predicate']}。")
                            count += 1
                reversed_pair = db.all("""SELECT * FROM relation WHERE workspace_id=? AND subject_entity=? AND object_entity=? AND status='active'""",
                                       (wid, m["object"], m["subject"]))
                if reversed_pair:
                    for r in reversed_pair:
                        self._conflict(wid, "direction_conflict", "关系方向冲突", "medium", cid, r["id"],
                                       f"旧图谱存在反向关系 {r['subject_entity']}-{r['predicate']}-{r['object_entity']}。")
                        count += 1
            db.execute("UPDATE claim SET status=? WHERE id=?", ("conflict_checked", cid))
        return count

    def _conflict(self, wid: str, ctype: str, title: str, severity: str, cid: str, rid: str, detail: str) -> str:
        gid = uid("conf")
        db.execute(
            "INSERT INTO conflict_group(id,workspace_id,conflict_type,title,status,severity,summary,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (gid, wid, ctype, title, "open", severity, detail, now())
        )
        db.execute(
            "INSERT INTO conflict_item(id,workspace_id,group_id,claim_id,relation_id,role,detail,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (uid("ci"), wid, gid, cid, None, "new_claim", detail, now())
        )
        db.execute(
            "INSERT INTO conflict_item(id,workspace_id,group_id,claim_id,relation_id,role,detail,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (uid("ci"), wid, gid, None, rid, "old_relation", detail, now())
        )
        return gid

    def score_claims(self, wid: str, claim_ids: List[str], source: Dict[str, Any]) -> int:
        scored = 0
        for cid in claim_ids:
            c = db.one("SELECT * FROM claim WHERE id=?", (cid,))
            if not c:
                continue
            evidence_score = {"strong_evidence": 0.95, "partial_evidence": 0.65, "weak_evidence": 0.4, "no_evidence": 0.1}.get(c["evidence_level"], 0.3)
            source_score = float(source.get("reliability", 0.8) or 0.8)
            maps = db.all("SELECT * FROM claim_triple_mapping WHERE claim_id=?", (cid,))
            schema_score = 0.9 if maps and all(m["schema_valid"] for m in maps) else 0.45
            conflicts = db.all("SELECT * FROM conflict_item WHERE claim_id=?", (cid,))
            high_conflict = any(db.one("SELECT severity FROM conflict_group WHERE id=?", (x["group_id"],))["severity"] == "high" for x in conflicts) if conflicts else False
            consistency_score = 0.35 if high_conflict else 0.65 if conflicts else 0.9
            structure_score = 0.75
            final = round(evidence_score*0.30 + source_score*0.20 + schema_score*0.20 + consistency_score*0.20 + structure_score*0.10, 4)
            if final >= 0.82 and not conflicts:
                risk, auto = "low", 1
            elif final >= 0.62:
                risk, auto = "medium", 0
            else:
                risk, auto = "high", 0
            db.execute(
                """INSERT INTO trust_score(id,workspace_id,claim_id,evidence_score,source_score,schema_score,consistency_score,structure_score,final_score,risk_level,auto_apply_allowed,rationale,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (uid("score"), wid, cid, evidence_score, source_score, schema_score, consistency_score, structure_score, final, risk, auto,
                 f"证据={evidence_score:.2f}, 来源={source_score:.2f}, schema={schema_score:.2f}, 一致性={consistency_score:.2f}", now())
            )
            db.execute("UPDATE claim SET status=? WHERE id=?", ("scored", cid))
            scored += 1
        return scored

    def generate_patches(self, wid: str, claim_ids: List[str]) -> List[str]:
        patch_ids = []
        for cid in claim_ids:
            c = db.one("SELECT * FROM claim WHERE id=?", (cid,))
            score = db.one("SELECT * FROM trust_score WHERE claim_id=? ORDER BY created_at DESC", (cid,))
            trust = float(score["final_score"]) if score else 0.5
            risk = score["risk_level"] if score else "medium"
            policy = "auto_apply_allowed" if score and score["auto_apply_allowed"] else "human_review"
            maps = db.all("SELECT * FROM claim_triple_mapping WHERE claim_id=?", (cid,))
            for m in maps:
                if m["predicate"] == "描述":
                    desc = m["object"]
                    if desc:
                        patch_ids.append(self._make_patch(wid, cid, "add_description", "description", m["subject"], {
                            "entity": m["subject"], "description": desc
                        }, trust, risk, policy, "Claim提供了实体描述，建议补充描述。"))
                    continue

                for ent in [m["subject"], m["object"]]:
                    if not self.entity_exists(wid, ent):
                        patch_ids.append(self._make_patch(wid, cid, "add_entity", "entity", ent, {
                            "canonical_name": ent, "entity_type": guess_type(ent, c["raw_text"]), "description": ""
                        }, trust, risk, policy, "Claim中出现旧图谱未包含的实体，建议新增实体。"))

                if not self.relation_exists(wid, m["subject"], m["predicate"], m["object"]):
                    conflicts = db.all("SELECT g.* FROM conflict_group g JOIN conflict_item i ON g.id=i.group_id WHERE i.claim_id=?", (cid,))
                    action = "add_relation"
                    rationale = "Claim映射出旧图谱未包含的关系，建议新增关系。"
                    before = {}
                    # If high relation type conflict on same pair, propose modify_relation.
                    for g in conflicts:
                        if g["conflict_type"] == "relation_type_conflict":
                            old_item = db.one("SELECT relation_id FROM conflict_item WHERE group_id=? AND role='old_relation'", (g["id"],))
                            if old_item and old_item["relation_id"]:
                                old_rel = db.one("SELECT * FROM relation WHERE id=?", (old_item["relation_id"],))
                                if old_rel:
                                    action = "modify_relation"
                                    before = old_rel
                                    rationale = "检测到旧关系类型可能错误，建议将旧关系修正为新Claim支持的关系。"
                                    break
                    payload = {"subject": m["subject"], "predicate": m["predicate"], "object": m["object"], "confidence": trust, "evidence": c["evidence_span"]}
                    pid = self._make_patch(wid, cid, action, "relation", relation_key(m["subject"], m["predicate"], m["object"]), payload, trust, risk, policy, rationale, before=before)
                    patch_ids.append(pid)

            db.execute("UPDATE claim SET status=? WHERE id=?", ("patch_generated", cid))
        return list(dict.fromkeys(patch_ids))

    def _make_patch(self, wid: str, cid: str, action: str, target_type: str, target_key: str, payload: Dict[str, Any], trust: float, risk: str, policy: str, rationale: str, before: Dict[str, Any] = None) -> str:
        pid = uid("patch")
        db.execute(
            """INSERT INTO patch(id,workspace_id,claim_id,action,target_type,target_key,payload_json,before_json,trust_score,risk_level,impact_json,status,policy,rationale,created_at,applied_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (pid, wid, cid, action, target_type, target_key, dumps(payload), dumps(before or {}), trust, risk, "{}", "pending", policy, rationale, now(), None)
        )
        return pid

    def compute_patch_impacts(self, wid: str, patch_ids: List[str]) -> int:
        relations = db.all("SELECT * FROM relation WHERE workspace_id=? AND status='active'", (wid,))
        degree = {}
        for r in relations:
            degree[r["subject_entity"]] = degree.get(r["subject_entity"], 0) + 1
            degree[r["object_entity"]] = degree.get(r["object_entity"], 0) + 1
        for pid in patch_ids:
            p = db.one("SELECT * FROM patch WHERE id=?", (pid,))
            payload = loads(p["payload_json"], {})
            impacted = set()
            if "subject" in payload:
                impacted.add(payload["subject"])
            if "object" in payload:
                impacted.add(payload["object"])
            if "entity" in payload:
                impacted.add(payload["entity"])
            if "canonical_name" in payload:
                impacted.add(payload["canonical_name"])
            impact = {
                "impacted_entities": sorted(impacted),
                "current_degrees": {x: degree.get(x, 0) for x in impacted},
                "downstream_risk": "high" if any(degree.get(x, 0) >= 5 for x in impacted) else "medium" if impacted else "low"
            }
            db.execute("UPDATE patch SET impact_json=? WHERE id=?", (dumps(impact), pid))
        return len(patch_ids)

    # ---------- entity/relation primitives ----------
    def entity_exists(self, wid: str, name: str) -> bool:
        return db.one("SELECT id FROM entity WHERE workspace_id=? AND canonical_name=? AND status='active'", (wid, normalize_name(name))) is not None

    def ensure_entity(self, wid: str, name: str, etype: str = "实验概念", description: str = "", source_claim_id: Optional[str] = None) -> str:
        name = normalize_name(name)
        row = db.one("SELECT id FROM entity WHERE workspace_id=? AND canonical_name=?", (wid, name))
        if row:
            if description:
                db.execute("UPDATE entity SET description=?, updated_at=? WHERE id=?", (description, now(), row["id"]))
            return row["id"]
        eid = uid("ent")
        db.execute(
            "INSERT INTO entity(id,workspace_id,canonical_name,entity_type,description,source_claim_id,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (eid, wid, name, etype or guess_type(name), description or "", source_claim_id, "active", now(), now())
        )
        # canonical alias
        try:
            db.execute(
                "INSERT INTO entity_alias(id,workspace_id,entity_id,alias,confidence,source_claim_id,created_at) VALUES(?,?,?,?,?,?,?)",
                (uid("alias"), wid, eid, name, 1.0, source_claim_id, now())
            )
        except Exception:
            pass
        return eid

    def add_description(self, wid: str, entity: str, desc: str, evidence_id: Optional[str], claim_id: Optional[str]) -> str:
        did = uid("desc")
        db.execute(
            "INSERT INTO description(id,workspace_id,entity_name,description,evidence_id,source_claim_id,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (did, wid, entity, desc, evidence_id, claim_id, "active", now(), now())
        )
        db.execute("UPDATE entity SET description=?, updated_at=? WHERE workspace_id=? AND canonical_name=?", (desc, now(), wid, entity))
        return did

    def relation_exists(self, wid: str, s: str, p: str, o: str) -> bool:
        return db.one("""SELECT id FROM relation WHERE workspace_id=? AND subject_entity=? AND predicate=? AND object_entity=? AND status='active'""",
                      (wid, normalize_name(s), normalize_predicate(p), normalize_name(o))) is not None

    def add_relation(self, wid: str, s: str, p: str, o: str, confidence: float, evidence_id: Optional[str], claim_id: Optional[str]) -> str:
        rid = uid("rel")
        db.execute(
            "INSERT INTO relation(id,workspace_id,subject_entity,predicate,object_entity,evidence_id,source_claim_id,confidence,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (rid, wid, normalize_name(s), normalize_predicate(p), normalize_name(o), evidence_id, claim_id, confidence, "active", now(), now())
        )
        return rid

    # ---------- patches & versions ----------
    def list_patches(self, wid: str, status: Optional[str] = None) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM patch WHERE workspace_id=?"
        params: Tuple[Any, ...] = (wid,)
        if status:
            sql += " AND status=?"
            params = (wid, status)
        sql += " ORDER BY created_at DESC"
        rows = db.all(sql, params)
        for r in rows:
            r["payload"] = loads(r.pop("payload_json"), {})
            r["before"] = loads(r.pop("before_json"), {})
            r["impact"] = loads(r.pop("impact_json"), {})
        return rows

    def apply_patches(self, wid: str, patch_ids: List[str], user_id: str = "") -> Dict[str, Any]:
        before = self.snapshot(wid)
        applied, failed = [], []
        for pid in patch_ids:
            p = db.one("SELECT * FROM patch WHERE id=? AND workspace_id=?", (pid, wid))
            if not p or p["status"] != "pending":
                failed.append({"id": pid, "reason": "not found or not pending"})
                continue
            ok, reason = self._apply_patch_row(wid, p)
            if ok:
                applied.append(pid)
                db.execute("UPDATE patch SET status='applied', applied_at=? WHERE id=?", (now(), pid))
            else:
                failed.append({"id": pid, "reason": reason})
        after = self.snapshot(wid)
        vid = None
        if applied:
            vid = self._create_version(wid, f"apply {len(applied)} patches", before, after, applied, user_id, "应用补丁生成新版本")
            db.log("apply_patches", wid, user_id, "version", vid, {"patches": applied, "failed": failed})
            self.generate_quality_report(wid)
        return {"applied": applied, "failed": failed, "version_id": vid}

    def _apply_patch_row(self, wid: str, p: Dict[str, Any]) -> Tuple[bool, str]:
        payload = loads(p["payload_json"], {})
        cid = p["claim_id"]
        evidence = db.one("SELECT * FROM claim_evidence WHERE claim_id=? ORDER BY created_at DESC", (cid,)) if cid else None
        evidence_id = evidence["id"] if evidence else None
        try:
            if p["action"] == "add_entity":
                self.ensure_entity(wid, payload["canonical_name"], payload.get("entity_type", "实验概念"), payload.get("description", ""), cid)
            elif p["action"] == "add_description":
                ent = payload["entity"]
                self.ensure_entity(wid, ent, guess_type(ent), "", cid)
                self.add_description(wid, ent, payload["description"], evidence_id, cid)
            elif p["action"] == "add_relation":
                self.ensure_entity(wid, payload["subject"], guess_type(payload["subject"]), "", cid)
                self.ensure_entity(wid, payload["object"], guess_type(payload["object"]), "", cid)
                if not self.relation_exists(wid, payload["subject"], payload["predicate"], payload["object"]):
                    self.add_relation(wid, payload["subject"], payload["predicate"], payload["object"], payload.get("confidence", p["trust_score"]), evidence_id, cid)
            elif p["action"] == "modify_relation":
                before = loads(p["before_json"], {})
                if before.get("id"):
                    db.execute("UPDATE relation SET status='deprecated', updated_at=? WHERE id=?", (now(), before["id"]))
                self.ensure_entity(wid, payload["subject"], guess_type(payload["subject"]), "", cid)
                self.ensure_entity(wid, payload["object"], guess_type(payload["object"]), "", cid)
                self.add_relation(wid, payload["subject"], payload["predicate"], payload["object"], payload.get("confidence", p["trust_score"]), evidence_id, cid)
            elif p["action"] == "delete_relation":
                db.execute("UPDATE relation SET status='deprecated', updated_at=? WHERE id=?", (now(), payload["relation_id"]))
            elif p["action"] == "alias_attach":
                ent = db.one("SELECT id FROM entity WHERE workspace_id=? AND canonical_name=?", (wid, payload["canonical_name"]))
                if not ent:
                    return False, "canonical entity not found"
                db.execute("INSERT OR IGNORE INTO entity_alias(id,workspace_id,entity_id,alias,confidence,source_claim_id,created_at) VALUES(?,?,?,?,?,?,?)",
                           (uid("alias"), wid, ent["id"], payload["alias"], payload.get("confidence", 0.9), cid, now()))
            else:
                return False, f"unsupported action {p['action']}"
            return True, "ok"
        except Exception as exc:
            return False, str(exc)

    def reject_patches(self, wid: str, patch_ids: List[str], user_id: str = "") -> Dict[str, Any]:
        rejected = []
        for pid in patch_ids:
            db.execute("UPDATE patch SET status='rejected' WHERE id=? AND workspace_id=? AND status='pending'", (pid, wid))
            rejected.append(pid)
        db.log("reject_patches", wid, user_id, "patch", ",".join(rejected), {})
        return {"rejected": rejected}

    def _create_version(self, wid: str, name: str, before: Dict[str, Any], after: Dict[str, Any], patch_ids: List[str], user_id: str = "", note: str = "") -> str:
        parent = db.one("SELECT * FROM version WHERE workspace_id=? ORDER BY version_no DESC LIMIT 1", (wid,))
        no = (parent["version_no"] + 1) if parent else 0
        vid = uid("ver")
        db.execute(
            "INSERT INTO version(id,workspace_id,parent_version_id,version_no,name,before_snapshot_json,after_snapshot_json,patch_ids_json,created_by,created_at,note) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (vid, wid, parent["id"] if parent else None, no, name, dumps(before), dumps(after), dumps(patch_ids), user_id, now(), note)
        )
        return vid

    def list_versions(self, wid: str) -> List[Dict[str, Any]]:
        rows = db.all("SELECT id,workspace_id,parent_version_id,version_no,name,patch_ids_json,created_by,created_at,note FROM version WHERE workspace_id=? ORDER BY version_no DESC", (wid,))
        for r in rows:
            r["patch_ids"] = loads(r.pop("patch_ids_json"), [])
        return rows

    def rollback_to_version(self, wid: str, version_id: str, user_id: str = "", reason: str = "") -> Dict[str, Any]:
        v = db.one("SELECT * FROM version WHERE id=? AND workspace_id=?", (version_id, wid))
        if not v:
            raise ValueError("version not found")
        target = loads(v["after_snapshot_json"], {})
        before = self.snapshot(wid)
        self._restore_snapshot(wid, target)
        after = self.snapshot(wid)
        new_vid = self._create_version(wid, f"rollback to v{v['version_no']}", before, after, [], user_id, reason or "版本回滚")
        db.execute(
            "INSERT INTO rollback_record(id,workspace_id,from_version_id,to_version_id,reason,created_by,created_at) VALUES(?,?,?,?,?,?,?)",
            (uid("rb"), wid, new_vid, version_id, reason, user_id, now())
        )
        db.log("rollback", wid, user_id, "version", version_id, {"new_version": new_vid, "reason": reason})
        self.generate_quality_report(wid)
        return {"rolled_back_to": version_id, "new_version_id": new_vid}

    def revoke_source(self, wid: str, source_id: str, user_id: str = "") -> Dict[str, Any]:
        src = db.one("SELECT * FROM source_document WHERE id=? AND workspace_id=?", (source_id, wid))
        if not src:
            raise ValueError("source not found")
        before = self.snapshot(wid)
        claims = db.all("SELECT id FROM claim WHERE source_id=?", (source_id,))
        claim_ids = [c["id"] for c in claims]
        for cid in claim_ids:
            db.execute("UPDATE claim SET status='deprecated' WHERE id=?", (cid,))
            db.execute("UPDATE relation SET status='deprecated', updated_at=? WHERE source_claim_id=?", (now(), cid))
            db.execute("UPDATE description SET status='deprecated', updated_at=? WHERE source_claim_id=?", (now(), cid))
        db.execute("UPDATE source_document SET status='revoked' WHERE id=?", (source_id,))
        after = self.snapshot(wid)
        vid = self._create_version(wid, f"revoke source {src['title']}", before, after, [], user_id, "按来源撤销相关知识")
        db.log("revoke_source", wid, user_id, "source", source_id, {"claims": claim_ids, "version": vid})
        self.generate_quality_report(wid)
        return {"revoked_source": source_id, "affected_claims": len(claim_ids), "version_id": vid}

    # ---------- graph/snapshot/quality/export ----------
    def snapshot(self, wid: str) -> Dict[str, Any]:
        nodes = db.all("SELECT canonical_name AS id, canonical_name AS label, entity_type AS type, description, status FROM entity WHERE workspace_id=? AND status='active' ORDER BY canonical_name", (wid,))
        edges = db.all("SELECT id,subject_entity AS source, object_entity AS target, predicate AS label, predicate, confidence, status, source_claim_id FROM relation WHERE workspace_id=? AND status='active' ORDER BY subject_entity,predicate,object_entity", (wid,))
        return {"nodes": nodes, "edges": edges}

    def _restore_snapshot(self, wid: str, snap: Dict[str, Any]) -> None:
        db.execute("UPDATE relation SET status='deprecated', updated_at=? WHERE workspace_id=?", (now(), wid))
        db.execute("UPDATE entity SET status='deprecated', updated_at=? WHERE workspace_id=?", (now(), wid))
        for n in snap.get("nodes", []):
            self.ensure_entity(wid, n["id"], n.get("type", "实验概念"), n.get("description", ""), None)
            db.execute("UPDATE entity SET status='active' WHERE workspace_id=? AND canonical_name=?", (wid, n["id"]))
        for e in snap.get("edges", []):
            if not self.relation_exists(wid, e["source"], e["predicate"], e["target"]):
                self.add_relation(wid, e["source"], e["predicate"], e["target"], e.get("confidence", 0.8), None, e.get("source_claim_id"))
            else:
                db.execute("""UPDATE relation SET status='active', updated_at=? WHERE workspace_id=? AND subject_entity=? AND predicate=? AND object_entity=?""",
                           (now(), wid, e["source"], e["predicate"], e["target"]))

    def graph(self, wid: str, view: str = "current") -> Dict[str, Any]:
        if view == "conflict":
            g = self.snapshot(wid)
            conflict_claims = db.all("SELECT DISTINCT claim_id FROM conflict_item WHERE workspace_id=? AND claim_id IS NOT NULL", (wid,))
            cids = {x["claim_id"] for x in conflict_claims}
            for e in g["edges"]:
                e["status"] = "conflict" if e.get("source_claim_id") in cids else "old"
            return g
        if view == "diff":
            latest = db.one("SELECT * FROM version WHERE workspace_id=? ORDER BY version_no DESC LIMIT 1", (wid,))
            if not latest:
                return self.snapshot(wid)
            before = loads(latest["before_snapshot_json"], {"nodes":[],"edges":[]})
            after = loads(latest["after_snapshot_json"], {"nodes":[],"edges":[]})
            return self._diff(before, after)
        return self.snapshot(wid)

    def _diff(self, old: Dict[str, Any], cur: Dict[str, Any]) -> Dict[str, Any]:
        old_nodes = {n["id"]: n for n in old.get("nodes", [])}
        cur_nodes = {n["id"]: n for n in cur.get("nodes", [])}
        nodes = []
        for nid in sorted(set(old_nodes) | set(cur_nodes)):
            if nid in cur_nodes and nid not in old_nodes:
                n = dict(cur_nodes[nid]); n["status"] = "added"
            elif nid in old_nodes and nid not in cur_nodes:
                n = dict(old_nodes[nid]); n["status"] = "deleted"
            else:
                n = dict(cur_nodes.get(nid) or old_nodes[nid]); n["status"] = "old"
                if old_nodes[nid].get("description") != cur_nodes[nid].get("description"):
                    n["status"] = "modified"
            nodes.append(n)
        def ek(e): return relation_key(e["source"], e["predicate"], e["target"])
        old_edges = {ek(e): e for e in old.get("edges", [])}
        cur_edges = {ek(e): e for e in cur.get("edges", [])}
        edges = []
        for eid in sorted(set(old_edges) | set(cur_edges)):
            if eid in cur_edges and eid not in old_edges:
                e = dict(cur_edges[eid]); e["status"] = "added"
            elif eid in old_edges and eid not in cur_edges:
                e = dict(old_edges[eid]); e["status"] = "deleted"
            else:
                e = dict(cur_edges.get(eid) or old_edges[eid]); e["status"] = "old"
            edges.append(e)
        return {"nodes": nodes, "edges": edges}

    def generate_quality_report(self, wid: str) -> Dict[str, Any]:
        nodes = db.all("SELECT * FROM entity WHERE workspace_id=? AND status='active'", (wid,))
        rels = db.all("SELECT * FROM relation WHERE workspace_id=? AND status='active'", (wid,))
        claims = db.all("SELECT * FROM claim WHERE workspace_id=?", (wid,))
        conflicts = db.all("SELECT * FROM conflict_group WHERE workspace_id=? AND status='open'", (wid,))
        patches = db.all("SELECT * FROM patch WHERE workspace_id=?", (wid,))
        low_rel = sum(1 for r in rels if r["predicate"] in {"相关","关联","有关"})
        evidence_bound = sum(1 for c in claims if c["evidence_level"] in {"strong_evidence","partial_evidence"})
        degree = {n["canonical_name"]: 0 for n in nodes}
        for r in rels:
            degree[r["subject_entity"]] = degree.get(r["subject_entity"], 0) + 1
            degree[r["object_entity"]] = degree.get(r["object_entity"], 0) + 1
        isolated = sum(1 for v in degree.values() if v == 0)
        scores = db.all("SELECT final_score FROM trust_score WHERE workspace_id=?", (wid,))
        avg_score = round(sum(s["final_score"] for s in scores) / len(scores), 4) if scores else 0
        metrics = {
            "entity_count": len(nodes),
            "relation_count": len(rels),
            "claim_count": len(claims),
            "evidence_coverage": round(evidence_bound / len(claims), 4) if claims else 0,
            "open_conflict_count": len(conflicts),
            "low_semantic_relation_ratio": round(low_rel / len(rels), 4) if rels else 0,
            "isolated_node_ratio": round(isolated / len(nodes), 4) if nodes else 0,
            "pending_patch_count": sum(1 for p in patches if p["status"] == "pending"),
            "applied_patch_count": sum(1 for p in patches if p["status"] == "applied"),
            "rejected_patch_count": sum(1 for p in patches if p["status"] == "rejected"),
            "average_trust_score": avg_score,
        }
        md = self._quality_markdown(metrics)
        qid = uid("qr")
        db.execute("INSERT INTO quality_report(id,workspace_id,metrics_json,markdown,created_at) VALUES(?,?,?,?,?)", (qid, wid, dumps(metrics), md, now()))
        return {"id": qid, "metrics": metrics, "markdown": md}

    def _quality_markdown(self, m: Dict[str, Any]) -> str:
        risk = "低" if m["open_conflict_count"] == 0 and m["low_semantic_relation_ratio"] < 0.05 else "中" if m["open_conflict_count"] < 5 else "高"
        return f"""# KG-EvoOps 图谱质量报告

## 总体风险等级：{risk}

| 指标 | 数值 |
|---|---:|
| 实体数量 | {m['entity_count']} |
| 关系数量 | {m['relation_count']} |
| Claim 数量 | {m['claim_count']} |
| 证据覆盖率 | {m['evidence_coverage']*100:.2f}% |
| 开放冲突数 | {m['open_conflict_count']} |
| 低语义关系比例 | {m['low_semantic_relation_ratio']*100:.2f}% |
| 孤立节点比例 | {m['isolated_node_ratio']*100:.2f}% |
| 待审核补丁数 | {m['pending_patch_count']} |
| 已应用补丁数 | {m['applied_patch_count']} |
| 平均可信度 | {m['average_trust_score']:.3f} |

## 系统建议

- 若开放冲突数较高，应优先进入冲突仲裁中心。
- 若低语义关系比例较高，应减少“相关”等泛化关系。
- 若孤立节点比例较高，应补充关系或删除无效实体。
- 未绑定证据的 Claim 不建议自动入库。
"""

    def overview(self, wid: str) -> Dict[str, Any]:
        latest_q = db.one("SELECT * FROM quality_report WHERE workspace_id=? ORDER BY created_at DESC LIMIT 1", (wid,))
        versions = self.list_versions(wid)
        return {
            "workspace": self.workspace(wid),
            "quality": loads(latest_q["metrics_json"], {}) if latest_q else self.generate_quality_report(wid)["metrics"],
            "latest_version": versions[0] if versions else None,
            "source_count": db.one("SELECT COUNT(*) AS c FROM source_document WHERE workspace_id=?", (wid,))["c"],
            "open_conflicts": db.one("SELECT COUNT(*) AS c FROM conflict_group WHERE workspace_id=? AND status='open'", (wid,))["c"],
            "pending_patches": db.one("SELECT COUNT(*) AS c FROM patch WHERE workspace_id=? AND status='pending'", (wid,))["c"],
        }

    def list_claims(self, wid: str) -> List[Dict[str, Any]]:
        rows = db.all("SELECT * FROM claim WHERE workspace_id=? ORDER BY created_at DESC", (wid,))
        for r in rows:
            r["products"] = loads(r.pop("products_json"), [])
        return rows

    def list_sources(self, wid: str) -> List[Dict[str, Any]]:
        return db.all("SELECT id,title,source_type,reliability,status,created_at FROM source_document WHERE workspace_id=? ORDER BY created_at DESC", (wid,))

    def list_conflicts(self, wid: str) -> List[Dict[str, Any]]:
        groups = db.all("SELECT * FROM conflict_group WHERE workspace_id=? ORDER BY created_at DESC", (wid,))
        for g in groups:
            g["items"] = db.all("SELECT * FROM conflict_item WHERE group_id=?", (g["id"],))
        return groups

    def latest_quality(self, wid: str) -> Dict[str, Any]:
        q = db.one("SELECT * FROM quality_report WHERE workspace_id=? ORDER BY created_at DESC LIMIT 1", (wid,))
        if not q:
            return self.generate_quality_report(wid)
        return {"id": q["id"], "metrics": loads(q["metrics_json"], {}), "markdown": q["markdown"], "created_at": q["created_at"]}

    def export(self, wid: str, kind: str) -> Tuple[str, str, str]:
        if kind == "entities.csv":
            rows = db.all("SELECT canonical_name,entity_type,description,status FROM entity WHERE workspace_id=? ORDER BY canonical_name", (wid,))
            return "text/csv", kind, self._csv(rows, ["canonical_name","entity_type","description","status"])
        if kind == "relations.csv":
            rows = db.all("SELECT subject_entity,predicate,object_entity,confidence,status,source_claim_id FROM relation WHERE workspace_id=? ORDER BY subject_entity,predicate,object_entity", (wid,))
            return "text/csv", kind, self._csv(rows, ["subject_entity","predicate","object_entity","confidence","status","source_claim_id"])
        if kind == "claims.csv":
            rows = self.list_claims(wid)
            return "text/csv", kind, self._csv(rows, ["id","claim_type","subject","predicate","object","process","condition","raw_text","evidence_level","status","confidence"])
        if kind == "patches.csv":
            rows = self.list_patches(wid)
            flat = []
            for r in rows:
                rr = dict(r)
                rr["payload"] = dumps(rr.get("payload", {}))
                rr["impact"] = dumps(rr.get("impact", {}))
                flat.append(rr)
            return "text/csv", kind, self._csv(flat, ["id","action","target_type","target_key","trust_score","risk_level","status","policy","rationale","payload","impact"])
        if kind == "version_history.json":
            return "application/json", kind, pretty(self.list_versions(wid))
        if kind == "diff_graph.json":
            return "application/json", kind, pretty(self.graph(wid, "diff"))
        if kind == "quality_report.md":
            return "text/markdown", kind, self.latest_quality(wid)["markdown"]
        raise ValueError("unknown export kind")

    def _csv(self, rows: List[Dict[str, Any]], fields: List[str]) -> str:
        import csv, io
        f = io.StringIO()
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fields})
        return f.getvalue()


service = KGEvoOpsService()
