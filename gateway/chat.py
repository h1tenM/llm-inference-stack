"""The chat API: POST /v1/chat, GET and DELETE /v1/conversations/{id}.

Every request carries an API key (Authorization: Bearer sk-...). The key decides the
user and the model. Conversations belong to the user, so any of their keys can use one,
and nobody else can read it even if they know its ID.
"""

import time
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

from gateway import keys
from gateway.db import REQUEST_TIMEOUT_S, r
from shared import schema
from shared.schema import Job, Message, Result

router = APIRouter(prefix="/v1")


class ChatRequest(BaseModel):
    conversation_id: str | None = None   # leave out to start a new conversation
    message: str = Field(min_length=1, max_length=4000)
    max_new_tokens: int = Field(default=schema.DEFAULT_MAX_NEW_TOKENS, ge=1)


class ChatResponse(BaseModel):
    conversation_id: str
    model: str
    reply: str
    prompt_tokens: int
    completion_tokens: int
    worker: str
    latency_ms: int


async def api_key(request: Request, authorization: str | None = Header(default=None)) -> dict:
    """Dependency: the API key's stored fields (user, name, model), or 401.
    Also saved on request.state, so the request event (app.py) can record who called."""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Missing API key. Send: Authorization: Bearer sk-...")
    key = await keys.lookup(r, authorization.removeprefix("Bearer ").strip())
    if not key:
        raise HTTPException(401, "Unknown API key.")
    request.state.key = key
    return key


async def check_owner(conv_id: str, user: str) -> None:
    """404 unless the conversation exists and belongs to this user.
    (404 rather than 403, so we don't reveal that someone else's conversation exists.)"""
    if await r.get(schema.conv_owner_key(conv_id)) != user:
        raise HTTPException(404, "Unknown conversation.")


@router.post("/chat")
async def chat(req: ChatRequest, request: Request, key: dict = Depends(api_key)) -> ChatResponse:
    started = time.time()
    user, model = key["user"], key["model"]
    if model not in schema.MODELS:
        raise HTTPException(400, f"This key's model '{model}' is no longer available. Edit the key.")

    # 1. Find or create the conversation.
    if req.conversation_id:
        conv_id = req.conversation_id
        await check_owner(conv_id, user)
    else:
        conv_id = str(uuid.uuid4())
        await r.set(schema.conv_owner_key(conv_id), user, ex=schema.CONV_TTL_S)
    request.state.conversation_id = conv_id   # for the request event

    # 2. Lock it, so two requests can't interleave their messages.
    lock = schema.conv_lock_key(conv_id)
    if not await r.set(lock, "1", nx=True, ex=schema.LOCK_TTL_S):
        raise HTTPException(409, "This conversation already has a request in flight.")

    try:
        # 3. Build the job: system prompt + stored history + the new message.
        #    The worker trims old messages if this doesn't fit the model's prompt limit.
        msgs_key = schema.conv_msgs_key(conv_id)
        history = [Message.model_validate_json(m) for m in await r.lrange(msgs_key, 0, -1)]
        user_msg = Message(role="user", content=req.message)
        job = Job(
            job_id=str(uuid.uuid4()),
            conversation_id=conv_id,
            model=model,
            messages=[Message(role="system", content=schema.SYSTEM_PROMPT), *history, user_msg],
            max_new_tokens=min(req.max_new_tokens, schema.MAX_NEW_TOKENS),
            enqueued_at=started,
            deadline=started + REQUEST_TIMEOUT_S,
        )

        # 4. Queue it for a worker running this model, and wait for the result.
        await r.lpush(schema.queue_key(model), job.model_dump_json())
        popped = await r.blpop([schema.result_key(job.job_id)], timeout=REQUEST_TIMEOUT_S)
        if popped is None:
            raise HTTPException(504, f"No worker answered within {REQUEST_TIMEOUT_S} s.")
        result = Result.model_validate_json(popped[1])
        if result.status != "ok":
            raise HTTPException(502, f"Worker error: {result.error}")

        # 5. Only now save both messages, keep the newest CONV_MAX_MESSAGES,
        #    and push the 24 h expiry forward.
        reply_msg = Message(role="assistant", content=result.reply)
        async with r.pipeline(transaction=True) as pipe:
            pipe.rpush(msgs_key, user_msg.model_dump_json(), reply_msg.model_dump_json())
            pipe.ltrim(msgs_key, -schema.CONV_MAX_MESSAGES, -1)
            pipe.expire(msgs_key, schema.CONV_TTL_S)
            pipe.expire(schema.conv_owner_key(conv_id), schema.CONV_TTL_S)
            await pipe.execute()
    finally:
        await r.delete(lock)

    return ChatResponse(
        conversation_id=conv_id,
        model=model,
        reply=result.reply,
        prompt_tokens=result.prompt_tokens,
        completion_tokens=result.completion_tokens,
        worker=result.worker,
        latency_ms=int((time.time() - started) * 1000),
    )


@router.get("/conversations/{conv_id}")
async def get_conversation(conv_id: str, key: dict = Depends(api_key)):
    await check_owner(conv_id, key["user"])
    msgs = await r.lrange(schema.conv_msgs_key(conv_id), 0, -1)
    return {"conversation_id": conv_id,
            "messages": [Message.model_validate_json(m) for m in msgs]}


@router.delete("/conversations/{conv_id}", status_code=204)
async def delete_conversation(conv_id: str, key: dict = Depends(api_key)):
    await check_owner(conv_id, key["user"])
    if await r.exists(schema.conv_lock_key(conv_id)):
        raise HTTPException(409, "This conversation has a request in flight. Try again shortly.")
    await r.delete(schema.conv_msgs_key(conv_id), schema.conv_owner_key(conv_id))
    return Response(status_code=204)
