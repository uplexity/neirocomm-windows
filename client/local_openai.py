"""Personal API keys live only in the account's DPAPI vault."""
import asyncio
import base64
import json
import re

import httpx

from telegram_ops import check, Refused


async def successful(response):
    if response.status_code == 429:
        await response.aread()
        try:
            reason = response.json().get("error") or {}
            quota = reason.get("code") == "insufficient_quota" or reason.get("type") == "insufficient_quota"
        except (ValueError,AttributeError):
            quota = False
        raise Refused("quota" if quota else "rate_limit")
    check(response.is_success, "cli")


async def streamed(client, body, part):
    from local_ai import Deltas
    deltas = Deltas(part)
    steps = {}
    async with client.stream("POST","responses",json=dict(body,stream=True,store=False)) as response:
        await successful(response)
        async for line in response.aiter_lines():
            if not line.startswith("data:"):
                continue
            value = line[5:].strip()
            if not value or value == "[DONE]":
                continue
            item = json.loads(value)
            kind = item.get("type","")
            if kind in ("response.output_text.delta", "response.refusal.delta"):
                await deltas.push(item["delta"])
            elif kind.startswith(("response.file_search_call.","response.web_search_call.")):
                await deltas.flush()
                key = steps.setdefault(item["item_id"],len(steps)+1)
                await part("progress",dict(type="file" if "file_search" in kind else "web",index=key,
                                           done=kind.endswith(".completed")))
            elif kind == "response.output_item.added" and (item.get("item") or {}).get("name") == "propose_change":
                await part("progress",dict(type="proposal"))
            elif kind in ("response.completed","response.failed","response.incomplete"):
                await deltas.flush()
                return item["response"]
            elif kind == "error":
                raise Refused("cli")
    raise Refused("cli")


async def execute_api(engine, op, data, part):
    s = engine.state
    key = s.get("api_key")
    check(key and len(key) < 1024 and key.isascii(), "provider")
    refs = s.setdefault("ai_objects", {})
    async with httpx.AsyncClient(base_url="https://api.openai.com/v1/", trust_env=False,
                                 follow_redirects=False, timeout=150,
                                 headers={"Authorization":"Bearer "+key}) as client:
        async def request(method, route, **args):
            r = await client.request(method, route, **args)
            await successful(r)
            return r.json()

        if op == "ai_ready":
            await request("GET","models")
            return dict(installed=True,connected=True)
        check(op == "openai")
        action = data["action"]
        if action == "response":
            q = data["request"]
            check(isinstance(q,dict) and set(q) <= {"input","instructions","model","reasoning","text",
                  "max_output_tokens","max_tool_calls","tools","parallel_tool_calls","tool_choice","store",
                  "temperature","include","truncation","top_p","service_tier","prompt_cache_key"})
            check(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,79}",q["model"]))
            for t in q.get("tools",[]):
                check(t["type"] in ("web_search","file_search","function"))
                if t["type"] == "file_search":
                    check(all(refs.get(n)=="vector" for n in t["vector_store_ids"]))
            inputs = q["input"]
            if isinstance(inputs,list):
                for item in inputs:
                    content = item.get("content",[])
                    if isinstance(content,list):
                        for value in content:
                            if value.get("file_id"):
                                check(refs.get(value["file_id"]) == "file")
                            if value.get("image_url"):
                                check(value["image_url"].startswith("data:image/"))
            result = (await streamed(client,q,part) if data.get("stream") else
                      await request("POST","responses",json=dict(q,store=False)))
            if result.get("error"):
                raise Refused("quota" if result["error"].get("code") == "insufficient_quota" else "cli")
            # Project completion data. Never return auth, provider errors or request headers.
            return {name:result[name] for name in (
                "id","created_at","model","object","output","parallel_tool_calls","status",
                "tool_choice","tools","usage","incomplete_details") if name in result}
        if action in ("vector","upload"):
            if action == "vector":
                result = await request("POST","vector_stores",json={"name":"neirocomm"})
            else:
                check(data["purpose"] in ("assistants","user_data"))
                check(type(data["size"]) is int and 0 < data["size"] <= 128*1024*1024,"large")
                name = data["name"]
                check(isinstance(name,str) and 0 < len(name) < 300 and not re.search(r'[/\\\x00-\x1f]',name))
                body = bytearray()
                while len(body) < data["size"]:
                    reply = await part("file",dict(offset=len(body)))
                    chunk = base64.b64decode(reply["chunk"],validate=True)
                    check(chunk and len(chunk) <= 2*1024*1024 and len(body)+len(chunk) <= data["size"])
                    body.extend(chunk)
                result = await request("POST","files",data={"purpose":data["purpose"]},
                                       files={"file":(name, bytes(body))})
            ref = result["id"]
            check(re.fullmatch("[A-Za-z0-9_-]{1,160}",ref))
            refs[ref] = "vector" if action=="vector" else "file"
            engine.save()
            return {"id":ref}
        f = data["file"]
        check(refs.get(f)=="file")
        if action=="delete_file":
            await request("DELETE","files/"+f)
            del refs[f]
            engine.save()
            return {}
        v = data["vector"]
        check(refs.get(v)=="vector")
        route = "vector_stores/"+v+"/files"
        if action == "detach":
            await request("DELETE",route+"/"+f)
            return {}
        check(action=="attach")
        item = await request("POST",route,json={"file_id":f})
        async with asyncio.timeout(160):
            while item["status"]=="in_progress":
                await asyncio.sleep(2)
                item = await request("GET",route+"/"+f)
        return {"status":item["status"]}
