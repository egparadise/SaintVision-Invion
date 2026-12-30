"""The authenticated project file API. The client never specifies a storage key."""

import asyncio
from uuid import UUID
from fastapi import BackgroundTasks, Depends, Request, Response
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from .errors import DomainError
from .storage import parse_uri
from .user_uploads import PART, chunks, manifest, missing, ready


def file_info(row):
    obj, version = row["object_id"], row["version_id"]
    return dict(
        objectId=obj,
        versionId=version,
        name=row["name"],
        sizeBytes=row["size_bytes"],
        sha256=row["content_hash"],
        uri=f"inv://files/{obj}/{version}",
    )


def part_info(row):
    return dict(index=row["part_index"], sizeBytes=row["size_bytes"], sha256=row["content_hash"])


def register(api, service, authenticated, key):
    root = "/v1/projects/{project_id}/storage"
    uploads = root + "/uploads"
    item = uploads + "/{upload_id}"
    files = root + "/files"
    auth = Depends(authenticated)

    @api.get(uploads + "/limits")
    def limits(project_id: str, identity=auth):
        user = identity.principal
        with service.db.transaction(user.tenant_id) as conn:
            service.authorize(conn, user, project_id)
            result = service.limits(conn, project_id, user.tenant_id)
        service.check_available(user.tenant_id)
        return result

    @api.post(uploads, status_code=201)
    def begin(project_id: str, request: Request, data: dict, identity=auth):
        row = service.begin(identity.principal, project_id, key(request), data)
        return dict(
            uploadId=row["upload_id"],
            state=row["state"],
            expiresAt=row["expires_at"],
            partBytes=PART,
        )

    @api.put(item + "/parts/{index}")
    async def put(project_id: str, upload_id: UUID, index: int, request: Request, identity=auth):
        length = getattr(request.state, "file_part_length", None)
        if not length:
            raise DomainError("VAL-0003", "Binary part required", 415)
        user = identity.principal

        def preflight():
            with service.db.transaction(user.tenant_id) as conn:
                row = service.lock(conn, user, project_id, upload_id)
                if (
                    index < 0
                    or length != min(PART, row["size_bytes"] - index * PART)
                    or row["state"] != "uploading"
                ):
                    raise DomainError("VAL-0003", "Part does not fit upload", 409)

        await run_in_threadpool(preflight)

        async def read():
            body = bytearray()
            async for chunk in request.stream():
                if len(body) + len(chunk) > length:
                    raise DomainError("VAL-0003", "Excess part data", 413)
                body.extend(chunk)
            if len(body) != length:
                raise DomainError("VAL-0003", "Incomplete part", 400)
            return bytes(body)

        try:
            body = await asyncio.wait_for(read(), 60)
        except TimeoutError:
            raise DomainError("VAL-0003", "Upload timed out", 408) from None
        return part_info(
            await run_in_threadpool(service.put, user, project_id, upload_id, index, body)
        )

    @api.get(item)
    def status(project_id: str, upload_id: UUID, identity=auth):
        user = identity.principal
        with service.db.transaction(user.tenant_id) as conn:
            row = service.lock(conn, user, project_id, upload_id)
            parts = conn.execute(
                """SELECT * FROM inv.user_upload_parts WHERE upload_id=%s
                AND phase='linked' ORDER BY part_index""",
                (upload_id,),
            )
            return dict(
                uploadId=upload_id,
                name=row["name"],
                sizeBytes=row["size_bytes"],
                state=row["state"],
                expiresAt=row["expires_at"],
                verifiedBytes=row["verified_bytes"],
                parts=[part_info(p) for p in parts],
                file=file_info(row) if row["state"] == "ready" else None,
            )

    @api.post(item + "/complete")
    def complete(
        project_id: str,
        upload_id: UUID,
        data: dict,
        response: Response,
        tasks: BackgroundTasks,
        identity=auth,
    ):
        if data:
            raise DomainError("VAL-0003", "Expected empty object", 422)
        state = service.transition(identity.principal, project_id, upload_id)
        if state == "verifying":
            response.status_code = 202
            tasks.add_task(service.verify, identity.principal, project_id, upload_id)
        return dict(uploadId=upload_id, state=state)

    @api.delete(item)
    def cancel(project_id: str, upload_id: UUID, identity=auth):
        return dict(
            uploadId=upload_id,
            state=service.transition(identity.principal, project_id, upload_id, True),
        )

    @api.get(files)
    def listing(project_id: str, cursor: UUID | None = None, identity=auth):
        user = identity.principal
        with service.db.transaction(user.tenant_id) as conn:
            service.authorize(conn, user, project_id)
            rows = conn.execute(
                """SELECT * FROM inv.user_uploads WHERE project_id=%s AND state='ready'
                AND (%s::uuid IS NULL OR object_id>%s) ORDER BY object_id LIMIT 101""",
                (project_id, cursor, cursor),
            ).fetchall()
            return dict(
                items=[file_info(r) for r in rows[:100]],
                nextCursor=rows[99]["object_id"] if len(rows) > 100 else None,
            )

    @api.get(files + "/resolve")
    def resolve(project_id: str, uri: str, identity=auth):
        user = identity.principal
        ref = parse_uri(uri)
        if ref.namespace != "files":
            raise missing()
        with service.db.transaction(user.tenant_id) as conn:
            service.authorize(conn, user, project_id)
            return file_info(ready(conn, user.tenant_id, project_id, ref.name, ref.version))

    @api.get(files + "/{object_id}/versions/{version_id}/workspace-input")
    def workspace_input(
        project_id: str, object_id: UUID, version_id: UUID, workspaceId: str, identity=auth
    ):
        from base64 import b64encode
        from .workspace_files import FORMAT, canonical
        from .workspace_resume import MAX_RESUME_CONTENT, bounded_snapshot

        user = identity.principal
        with service.db.transaction(user.tenant_id) as conn:
            service.authorize(conn, user, project_id)
            row = ready(conn, user.tenant_id, project_id, object_id, version_id)
            if row["size_bytes"] > MAX_RESUME_CONTENT:
                raise DomainError("STORE-0020", "Workspace input exceeds 32 KiB", 413)
            parts = manifest(conn, row)
        (data,) = chunks(service.stores, parts, row["size_bytes"], row["content_hash"])
        raw = canonical(
            dict(
                format=FORMAT,
                workspaceId=workspaceId,
                directories=[],
                files=[
                    dict(
                        path="input.bin",
                        executable=False,
                        sizeBytes=len(data),
                        sha256=row["content_hash"],
                        dataBase64=b64encode(data).decode("ascii"),
                    )
                ],
            )
        )
        bounded_snapshot(raw, workspaceId)
        return dict(snapshotBase64=b64encode(raw).decode("ascii"))

    @api.get(files + "/{object_id}/versions/{version_id}/content")
    def download(project_id: str, object_id: UUID, version_id: UUID, identity=auth):
        user = identity.principal
        with service.db.transaction(user.tenant_id) as conn:
            service.authorize(conn, user, project_id)
            row = ready(conn, user.tenant_id, project_id, object_id, version_id)
            parts = manifest(conn, row)
        return StreamingResponse(
            chunks(service.stores, parts, row["size_bytes"], row["content_hash"]),
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": 'attachment; filename="download.bin"',
                "Content-Length": str(row["size_bytes"]),
                "X-Content-SHA256": row["content_hash"],
            },
        )
