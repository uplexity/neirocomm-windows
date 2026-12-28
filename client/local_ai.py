"""User-selected native CLIs only. No login or key material crosses the device link."""
import asyncio
import base64
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import uuid

from telegram_ops import check, Refused

EFFORT = {"", "low", "medium", "high", "xhigh", "max", "persistent"}
MODELS = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,79}")
CLIP = {"name":"view_clip", "description":"Read the attached video. Request an overview first, then at most two intervals up to 60 seconds.",
        "inputSchema":{"type":"object","additionalProperties":False,
             "properties":{"overview":{"type":"boolean"},"start":{"type":"number"},"end":{"type":"number"}},
             "required":["overview","start","end"]}}


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",",":"))


def executable(state):
    name = state["provider"]
    binary = Path(state["binary"])
    check(name in {"codex","claude"} and binary.is_absolute() and
          binary.name.lower() == name + ".exe" and binary.is_file(), "cli")
    return str(binary)


def environment():
    return {k:v for k,v in os.environ.items() if k.upper() in {
        "USERPROFILE","APPDATA","LOCALAPPDATA","TEMP","TMP","HOMEDRIVE",
        "HOMEPATH","SYSTEMROOT","WINDIR","PATH","COMSPEC","PATHEXT",
        "PROGRAMFILES","PROGRAMFILES(X86)","PROGRAMDATA","USERNAME"}}


@asynccontextmanager
async def run(binary, args, cwd):
    p = await asyncio.create_subprocess_exec(binary, *args, cwd=cwd, env=environment(),
          creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),
          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, limit=16*1024*1024)
    try:
        yield p
    finally:
        if p.returncode is None:
            try:
                p.kill()
            except ProcessLookupError:
                pass
            await p.wait()


async def send(p, data):
    p.stdin.write((encode(data)+"\n").encode())
    await p.stdin.drain()


def cost(i=0, o=0, cached=0, written=0, thinking=0):
    return {k:int(v or 0) for k,v in dict(input=i, output=o, cached=cached, written=written, reasoning=thinking).items()}


def failure(value):
    # Never relay stderr, account information, the JSON-RPC error or the command line.
    text = str(value).lower()
    if any(k in text for k in ("model_not_found", "model_unavailable", "unsupported_model", "model is not supported")):
        return Refused("model_unavailable")
    if any(k in text for k in ("usage_limit", "quota", "usage limit")):
        return Refused("quota")
    return Refused("rate_limit" if "rate_limit" in text or "rate limit" in text else "cli")


class Deltas:
    """Bound latency without one HTTPS round trip per generated token."""
    def __init__(self, part):
        self.part, self.text, self.last = part, "", 0.0

    async def push(self, text):
        check(isinstance(text,str),"cli")
        self.text += text
        if len(self.text) >= 512 or time.monotonic()-self.last >= 0.12:
            await self.flush()

    async def flush(self):
        while self.text:
            await self.part("delta", {"text":self.text[:65536]})
            self.text = self.text[65536:]
        self.last = time.monotonic()


async def codex(binary, op, data, part, cwd):
    config = {"approval_policy":"never", "sandbox_mode":"read-only", "web_search":"disabled",
              "agents.enabled":False, "project_doc_max_bytes":0, "apps._default.enabled":False,
              "mcp_servers":{}, "analytics.enabled":False, "forced_login_method":"chatgpt"}
    for name in ("shell_tool","unified_exec","experimental_use_unified_exec_tool","apply_patch_freeform",
                 "code_mode","code_mode_host","js_repl","apps","connectors","plugins","multi_agent",
                 "multi_agent_v2","collab","browser_use","computer_use","view_image","image_generation",
                 "imagegenext","memories","memory_tool","hooks","codex_hooks","plugin_hooks","goals",
                 "tool_search","tool_suggest","skill_search","workspace_dependencies"):
        config["features."+name] = False
    args = ["app-server", "--listen", "stdio://"]
    for k,v in config.items():
        args.extend(("-c", k+"="+encode(v)))
    async with run(binary,args,cwd) as p:
        counter, pending = 0, []

        async def event():
            while line := await p.stdout.readline():
                try:
                    item = json.loads(line)
                    if isinstance(item, dict):
                        return item
                except ValueError:
                    pass
            raise Refused("cli")

        async def request(method, arg):
            nonlocal counter
            counter += 1
            await send(p, dict(id=counter, method=method, params=arg))
            while True:
                packet = await event()
                if "method" in packet:
                    if "id" in packet:
                        await send(p, dict(id=packet["id"],error=dict(code=-32601,message="Unavailable")))
                    elif method == "turn/start":
                        pending.append(packet)
                    continue
                if packet.get("id") == counter:
                    if "error" in packet:
                        raise failure(packet["error"])
                    return packet["result"]

        await request("initialize", dict(clientInfo=dict(name="neiro_commenting",version="1.0.0"),
                                         capabilities=dict(experimentalApi=True)))
        await send(p, dict(method="initialized",params={}))
        if op == "models":
            models, cursors = [], set()
            params = dict(limit=100,includeHidden=False)
            for _ in range(10):
                result = await request("model/list", params)
                for row in result.get("data", []):
                    name = row["model"]
                    if row.get("hidden") or not MODELS.fullmatch(name):
                        continue
                    efforts = [dict(reasoningEffort=item["reasoningEffort"],
                                    description=str(item.get("description",""))[:512])
                               for item in row.get("supportedReasoningEfforts",[])
                               if item.get("reasoningEffort") in EFFORT]
                    models.append(dict(id=name, name=str(row["displayName"])[:100],
                               default=bool(row.get("isDefault")), reasoning_efforts=efforts,
                               default_reasoning_effort=row.get("defaultReasoningEffort","")))
                cursor = result.get("nextCursor")
                if not cursor or cursor in cursors:
                    break
                cursors.add(cursor)
                params["cursor"] = cursor
            return dict(models=models)
        account = (await request("account/read",dict(refreshToken=False))).get("account")
        check(account and account.get("type") == "chatgpt", "cli")
        if op == "ai_ready":
            return dict(installed=True, connected=True)
        setup = dict(model=data["model"] or None, cwd=str(cwd), approvalPolicy="never",
                     sandbox="read-only", baseInstructions=data["instructions"],
                     ephemeral=True, serviceName="neiro_commenting",
                     config=dict(web_search="live" if data["web"] else "disabled"))
        if data["clip"]:
            setup.update(isolatedDynamicTools=True, environments=[], dynamicTools=[CLIP],
                         developerInstructions=data["clip"])
        thread = await request("thread/start",setup)
        tid = thread["thread"]["id"]
        content = [dict(type="text",text=data["text"])]
        content.extend(dict(type="image",url="data:image/jpeg;base64,"+image) for image in data["images"])
        turn = dict(threadId=tid, input=content, outputSchema=data["schema"])
        if data["effort"]:
            turn["effort"] = data["effort"]
        turn_id = (await request("turn/start",turn))["turn"]["id"]
        output, usage, web = "", {}, {}
        deltas = Deltas(part)
        while True:
            packet = pending.pop(0) if pending else await event()
            method, params = packet.get("method"), packet.get("params") or {}
            if "id" in packet and method:
                if (method == "item/tool/call" and data["clip"] and params.get("tool") == "view_clip"
                        and params.get("threadId") == tid and params.get("turnId") == turn_id):
                    args = params["arguments"]
                    check(isinstance(args, dict) and set(args) == {"overview","start","end"})
                    await send(p, dict(id=packet["id"],result=await part("clip",args)))
                else:
                    await send(p, dict(id=packet["id"],error=dict(code=-32601,message="Unavailable")))
                continue
            if params.get("threadId",tid) != tid or params.get("turnId",turn_id) != turn_id:
                continue
            if method == "thread/tokenUsage/updated":
                u = params["tokenUsage"].get("last") or params["tokenUsage"]["total"]
                usage = cost(u.get("inputTokens"),u.get("outputTokens"),u.get("cachedInputTokens"),
                             u.get("cacheWriteTokens"),u.get("reasoningOutputTokens"))
            if method == "item/agentMessage/delta" and data["stream"]:
                await deltas.push(params.get("delta",""))
            if method in ("item/started","item/completed"):
                item = params["item"]
                if item.get("type") == "webSearch":
                    index = web.setdefault(item["id"],len(web)+1)
                    check(data["web"] and len(web) <= data["web_limit"], "cli")
                    if data["stream"]:
                        await deltas.flush()
                        await part("progress",dict(type="web",index=index,done=method=="item/completed"))
                if method == "item/completed" and item["type"] == "agentMessage":
                    output = item["text"]
            if method == "turn/completed" and params["turn"]["id"] == turn_id:
                if params["turn"]["status"] != "completed" or not output:
                    raise failure(params["turn"].get("error"))
                await deltas.flush()
                check(isinstance(json.loads(output),dict), "cli")
                return dict(text=output, model=data["model"], usage=usage, web_calls=len(web))


async def claude(engine, binary, op, data, part, cwd):
    if op == "ai_ready":
        async with run(binary,["auth","status","--json"],cwd) as p:
            out, _ = await p.communicate()
            details = json.loads(out)
            check(not p.returncode and details.get("loggedIn") is True
                  and details.get("authMethod") in ("claude.ai","oauth_token"),"cli")
            return dict(installed=True, connected=True)
    model = data["model"]
    check(model in ("haiku","sonnet","opus") or model.startswith("claude-"),"cli")
    check(not data["clip"])
    schema = encode(data["schema"])
    instructions = Path(cwd)/"instructions.txt"
    instructions.write_text(data["instructions"], encoding="utf8")
    args = ["--safe-mode","--restricted","-p","--input-format","stream-json","--output-format","stream-json",
            "--verbose","--include-partial-messages","--json-schema",schema,"--model",model,
            "--system-prompt-file",str(instructions),"--system-prompt-snapshot","off","--setting-sources","",
            "--strict-mcp-config","--mcp-config",'{"mcpServers":{}}',"--disable-slash-commands","--no-chrome",
            "--tools","WebSearch" if data["web"] else "", "--disallowedTools","mcp__*",
            "--max-turns",str(3+data["web_limit"])]
    if data["web"]:
        args += ["--allowedTools","WebSearch"]
    if data["effort"] and model != "haiku":
        args += ["--effort",data["effort"]]
    handle = data.get("handle")
    work = cwd
    if handle:
        check(re.fullmatch("[0-9a-f]{32}",handle))
        work = engine.vault.path.parent / "claude"
        work.mkdir(exist_ok=True)
        threads = engine.state.setdefault("claude_threads",{})
        if data.get("resume"):
            check(handle in threads, "cli")
            args += ["--resume",str(uuid.UUID(threads[handle]))]
        else:
            check(handle not in threads)
            threads[handle] = str(uuid.uuid4())
            engine.save()
            args += ["--session-id",threads[handle]]
    else:
        args += ["--no-session-persistence"]
    content = [dict(type="text",text=data["text"])]
    for image in data["images"]:
        content.append(dict(type="image",source=dict(type="base64",media_type="image/jpeg",data=image)))
    blocks, web, final = {}, 0, {}
    deltas = Deltas(part)
    async with run(binary,args,work) as p:
        await send(p,dict(type="user",message=dict(role="user",content=content)))
        p.stdin.close()
        while line := await p.stdout.readline():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if item.get("type") == "result":
                final = item
            if item.get("type") == "stream_event" and data["stream"]:
                ev = item.get("event", {})
                index = ev.get("index")
                if ev.get("type") == "content_block_start":
                    blocks[index] = (ev.get("content_block") or {}).get("name")
                delta = ev.get("delta",{})
                if (delta.get("type") == "input_json_delta"
                        and blocks.get(index) in ("StructuredOutput","structured_output")):
                    await deltas.push(delta.get("partial_json",""))
            if item.get("type") == "assistant":
                for block in item.get("message",{}).get("content", []):
                    if block.get("type") == "tool_use" and block.get("name") in ("WebSearch","web_search"):
                        web += 1
                        check(data["web"] and web <= data["web_limit"], "cli")
                        if data["stream"]:
                            await deltas.flush()
                            await part("progress",dict(type="web",index=web,done=True))
        if await p.wait() or final.get("is_error") or final.get("subtype") != "success":
            raise failure(final)
        await deltas.flush()
        value = final.get("structured_output")
        check(isinstance(value, dict), "cli")
        u = final.get("usage",{})
        cached, written = int(u.get("cache_read_input_tokens",0)), int(u.get("cache_creation_input_tokens",0))
        usage = cost(u.get("input_tokens",0)+cached+written,u.get("output_tokens"),cached,written)
        return dict(text=encode(value), model=model, usage=usage, web_calls=web)


async def execute(engine, op, data, part):
    state = engine.state
    provider = state["provider"]
    check(data.get("provider") == provider and provider in ("codex","claude","openai"),"provider")
    if provider == "openai":
        from local_openai import execute_api
        return await execute_api(engine,op,data,part)
    check(op in ("ai","ai_ready") or op=="models" and provider=="codex")
    if op == "ai":
        check(not data["model"] or MODELS.fullmatch(data["model"]))
        check(data["effort"] in EFFORT and type(data["web"]) is bool and
              type(data["web_limit"]) is int and 0 <= data["web_limit"] <= 3)
        check(isinstance(data["schema"],dict) and isinstance(data["text"],str)
              and isinstance(data["instructions"],str) and isinstance(data["clip"],str))
        check(len(data["images"]) <= 100)
        for frame in data["images"]:
            check(len(frame) <= 12_000_000 and base64.b64decode(frame,validate=True))
    binary = executable(state)
    async with asyncio.timeout(600 if op=="ai" else 30):
        with tempfile.TemporaryDirectory(prefix="neirocomm-") as cwd:
            if provider == "codex":
                return await codex(binary,op,data,part,cwd)
            return await claude(engine,binary,op,data,part,cwd)

