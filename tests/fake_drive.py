"""An in-memory fake of the parts of the Drive v3 REST API that app.sync.google uses.

It parses the exact query shapes the client emits, multipart and resumable uploads, metadata
patches and permissions, so DriveStorage can be exercised over real HTTP request shapes via
httpx.MockTransport. Access control is modelled per user: a user sees files they own or that
sit (transitively) in a folder shared with them.
"""
from __future__ import annotations

import itertools
import json
import re
from typing import Any, Dict, List, Optional

import httpx

_ids = itertools.count(1)


class FakeDrive:
    def __init__(self) -> None:
        self.files: Dict[str, Dict[str, Any]] = {}
        self.content: Dict[str, bytes] = {}
        self.perms: Dict[str, List[Dict[str, Any]]] = {}
        self.sessions: Dict[str, Dict[str, Any]] = {}
        self.calls = 0

    # ── access model ──
    def _role(self, user: str, fid: Optional[str]) -> Optional[str]:
        seen = set()
        while fid and fid not in seen:
            seen.add(fid)
            f = self.files.get(fid)
            if not f:
                return None
            if f["owner"] == user:
                return "owner"
            for p in self.perms.get(fid, []):
                if p.get("emailAddress") == user or p["type"] == "anyone":
                    return p["role"]
            fid = (f.get("parents") or [None])[0]
        return None

    def transport(self, user: str) -> httpx.MockTransport:
        return httpx.MockTransport(lambda req: self.handle(user, req))

    def client(self, user: str):
        from app.sync.google import DriveClient

        return DriveClient(lambda force=False: user, http=httpx.Client(transport=self.transport(user)),
                           sleep=lambda s: None)

    # ── request handling ──
    def handle(self, user: str, req: httpx.Request) -> httpx.Response:
        self.calls += 1
        path = req.url.path
        params = dict(req.url.params)
        m = re.match(r"^/(upload/)?drive/v3/files(?:/([^/]+))?(?:/permissions(?:/([^/]+))?)?$", path)
        if req.url.host == "upload.session":
            return self._finish_session(user, req)
        if not m:
            return httpx.Response(404, text="unknown endpoint")
        is_upload, fid, perm_id = bool(m.group(1)), m.group(2), m.group(3)
        if "/permissions" in path:
            return self._permissions(user, req, fid, perm_id)
        if is_upload:
            return self._upload(user, req, fid, params)
        if req.method == "GET" and not fid:
            return self._list(user, params["q"])
        if fid and fid not in self.files:
            return httpx.Response(404, text="File not found")
        role = self._role(user, fid) if fid else None
        if req.method == "GET":
            if role is None:
                return httpx.Response(404, text="File not found")
            if params.get("alt") == "media":
                return httpx.Response(200, content=self.content.get(fid, b""))
            return httpx.Response(200, json=self._public(user, self.files[fid]))
        if req.method == "POST":  # create folder (metadata only)
            meta = json.loads(req.content)
            parent = (meta.get("parents") or [None])[0]
            if parent and self._role(user, parent) not in ("owner", "writer"):
                return httpx.Response(403, text="insufficientFilePermissions")
            new = self._new(user, meta)
            return httpx.Response(200, json={"id": new["id"]})
        if req.method == "PATCH":
            if role not in ("owner", "writer"):
                return httpx.Response(403, text="insufficientFilePermissions")
            meta = json.loads(req.content)
            self.files[fid].update({k: v for k, v in meta.items() if k in ("name", "appProperties")})
            return httpx.Response(200, json={"id": fid})
        if req.method == "DELETE":
            if role != "owner" and self.files[fid]["owner"] != user:
                return httpx.Response(403, text="insufficientFilePermissions")
            self._delete(fid)
            return httpx.Response(204)
        return httpx.Response(400)

    def _new(self, user: str, meta: Dict[str, Any]) -> Dict[str, Any]:
        fid = f"f{next(_ids)}"
        rec = {
            "id": fid, "name": meta.get("name", ""), "mimeType": meta.get("mimeType", "application/octet-stream"),
            "parents": meta.get("parents") or [], "appProperties": meta.get("appProperties") or {},
            "owner": user, "createdTime": f"{next(_ids):010d}", "trashed": False,
        }
        self.files[fid] = rec
        return rec

    def _delete(self, fid: str) -> None:
        for child in [c for c, f in self.files.items() if fid in f["parents"]]:
            self._delete(child)
        self.files.pop(fid, None)
        self.content.pop(fid, None)

    def _public(self, user: str, f: Dict[str, Any]) -> Dict[str, Any]:
        role = self._role(user, f["id"])
        return {
            **{k: v for k, v in f.items() if k != "owner"},
            "owners": [{"emailAddress": f["owner"]}],
            "capabilities": {"canEdit": role in ("owner", "writer")},
            "webViewLink": f"https://drive.google.com/drive/folders/{f['id']}",
        }

    def _list(self, user: str, q: str) -> httpx.Response:
        parents = re.findall(r"'([^']+)' in parents", q)
        names = re.findall(r"name = '((?:[^'\\]|\\.)*)'", q)
        props = re.findall(r"appProperties has \{ key='([^']+)' and value='([^']*)' \}", q)
        out = []
        for f in sorted(self.files.values(), key=lambda f: f["createdTime"]):
            role = self._role(user, f["id"])
            if role is None or f["trashed"]:
                continue
            if parents and parents[0] not in f["parents"]:
                continue
            if names and f["name"] != names[0].replace("\\'", "'").replace("\\\\", "\\"):
                continue
            if any(f["appProperties"].get(k) != v for k, v in props):
                continue
            if "'me' in owners" in q and f["owner"] != user:
                continue
            if "sharedWithMe" in q and (f["owner"] == user or role is None):
                continue
            if "mimeType = 'application/vnd.google-apps.folder'" in q and f["mimeType"] != "application/vnd.google-apps.folder":
                continue
            out.append(self._public(user, f))
        return httpx.Response(200, json={"files": out})

    def _parse_multipart(self, req: httpx.Request):
        boundary = req.headers["content-type"].split("boundary=")[1]
        parts = req.content.split(f"--{boundary}".encode())
        meta_part, media_part = parts[1], parts[2]
        meta = json.loads(meta_part.split(b"\r\n\r\n", 1)[1].strip())
        media = media_part.split(b"\r\n\r\n", 1)[1][:-2]
        return meta, media

    def _store(self, user: str, fid: Optional[str], meta: Dict[str, Any], media: bytes) -> httpx.Response:
        if fid:
            if fid not in self.files:
                return httpx.Response(404)
            if self._role(user, fid) not in ("owner", "writer"):
                return httpx.Response(403, text="insufficientFilePermissions")
            self.files[fid]["appProperties"].update(meta.get("appProperties") or {})
        else:
            parent = (meta.get("parents") or [None])[0]
            if parent and self._role(user, parent) not in ("owner", "writer"):
                return httpx.Response(403, text="insufficientFilePermissions")
            fid = self._new(user, meta)["id"]
        self.content[fid] = media
        return httpx.Response(200, json={"id": fid})

    def _upload(self, user: str, req: httpx.Request, fid: Optional[str], params: Dict[str, str]) -> httpx.Response:
        if params.get("uploadType") == "resumable":
            token = f"s{next(_ids)}"
            self.sessions[token] = {"fid": fid, "meta": json.loads(req.content or b"{}")}
            return httpx.Response(200, headers={"Location": f"https://upload.session/{token}"})
        meta, media = self._parse_multipart(req)
        return self._store(user, fid, meta, media)

    def _finish_session(self, user: str, req: httpx.Request) -> httpx.Response:
        sess = self.sessions.pop(req.url.path.strip("/"))
        return self._store(user, sess["fid"], sess["meta"], req.content)

    def _permissions(self, user: str, req: httpx.Request, fid: str, perm_id: Optional[str]) -> httpx.Response:
        if fid not in self.files or self._role(user, fid) is None:
            return httpx.Response(404)
        perms = self.perms.setdefault(fid, [])
        if req.method == "GET":
            owner = {"id": "owner", "type": "user", "role": "owner", "emailAddress": self.files[fid]["owner"]}
            return httpx.Response(200, json={"permissions": [owner] + perms})
        if self._role(user, fid) not in ("owner", "writer"):
            return httpx.Response(403, text="insufficientFilePermissions")
        if req.method == "POST":
            body = json.loads(req.content)
            p = {"id": f"p{next(_ids)}", **body}
            perms.append(p)
            return httpx.Response(200, json=p)
        if req.method == "DELETE":
            self.perms[fid] = [p for p in perms if p["id"] != perm_id]
            return httpx.Response(204)
        return httpx.Response(400)
