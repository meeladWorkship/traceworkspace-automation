"""One cancellable HTTP exchange per inference. h11 ships with uvicorn."""
import asyncio
import json
from urllib.parse import urlsplit
import h11


async def chat(api, body):
    url=urlsplit(api+"/api/chat")
    secure=url.scheme=="https"
    if url.scheme not in ("http","https") or not url.hostname:
        raise ValueError("Invalid Ollama endpoint")
    conn=h11.Connection(h11.CLIENT)
    headers=[("host",url.netloc),("content-type","application/json"),
             ("content-length",str(len(body))),("connection","close")]
    reader,writer=await asyncio.open_connection(url.hostname,url.port or (443 if secure else 80),ssl=secure)
    try:
        for event in (h11.Request(method="POST",target=url.path,headers=headers),
                      h11.Data(data=body),h11.EndOfMessage()):
            writer.write(conn.send(event))
        await writer.drain()
        response=bytearray()
        while True:
            event=conn.next_event()
            if event is h11.NEED_DATA:
                conn.receive_data(await reader.read(65536))
            elif isinstance(event,h11.Response):
                if event.status_code!=200:
                    raise ValueError(f"Ollama returned HTTP {event.status_code}")
            elif isinstance(event,h11.Data):
                response.extend(event.data)
                if len(response)>4_000_000:
                    raise ValueError("Oversized Ollama response")
            elif isinstance(event,h11.EndOfMessage):
                return json.loads(response)
            elif isinstance(event,h11.ConnectionClosed):
                raise ConnectionError("Incomplete Ollama response")
    finally:
        # No executor thread or shutdown wait can outlive the inference deadline.
        writer.transport.abort()
