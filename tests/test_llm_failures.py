import httpx
import pytest
from nimbusdesk.agent.llm import OllamaClient


@pytest.mark.parametrize('error_kind',['429','503','timeout'])
@pytest.mark.asyncio
async def test_llm_recovery_before_text(monkeypatch,error_kind):
    client=OllamaClient.__new__(OllamaClient)
    client.max_retries=1
    attempts=[]
    request=httpx.Request('POST','http://model/api/chat')
    async def once(messages,tools=None):
        attempts.append(1)
        if len(attempts)==1:
            if error_kind=='timeout': raise httpx.ReadTimeout('simulated',request=request)
            response=httpx.Response(int(error_kind),request=request)
            raise httpx.HTTPStatusError('simulated',request=request,response=response)
        yield {'message':{'content':'ok'},'done':True,'prompt_eval_count':1,'eval_count':1}
    async def backoff(exc,attempt): pass
    monkeypatch.setattr(client,'_stream_once',once);monkeypatch.setattr(client,'_backoff',backoff)
    result=await client.collect_chat([])
    assert result['message']['content']=='ok'
    assert len(attempts)==2


@pytest.mark.asyncio
async def test_llm_does_not_retry_after_partial(monkeypatch):
    client=OllamaClient.__new__(OllamaClient);client.max_retries=1;attempts=[];parts=[]
    async def once(messages,tools=None):
        attempts.append(1)
        yield {'message':{'content':'partial'},'done':False}
        raise httpx.ReadTimeout('simulated')
    async def capture(text): parts.append(text)
    monkeypatch.setattr(client,'_stream_once',once)
    with pytest.raises(httpx.ReadTimeout): await client.collect_chat([],on_text=capture)
    assert attempts==[1] and parts==['partial']


@pytest.mark.asyncio
async def test_llm_retry_is_bounded(monkeypatch):
    client=OllamaClient.__new__(OllamaClient);client.max_retries=1;attempts=[]
    async def once(messages,tools=None):
        attempts.append(1);raise httpx.ReadTimeout('simulated')
        yield {}  # async generator
    async def backoff(exc,attempt): pass
    monkeypatch.setattr(client,'_stream_once',once);monkeypatch.setattr(client,'_backoff',backoff)
    with pytest.raises(httpx.ReadTimeout): await client.collect_chat([])
    assert len(attempts)==2
