"""One bounded REAL AI generation; Bling calls forbidden, own TEST_ cache removed."""
import asyncio
import uuid
from unittest.mock import AsyncMock
import dropper_content as content
import bling_service


def test_one_real_ai_call_and_persisted_cache(monkeypatch):
    real_chat=content.LlmChat
    calls=[]
    class CountedChat:
        def __init__(self,**kw): self.chat=real_chat(**kw)
        def with_model(self,*args): self.chat=self.chat.with_model(*args); return self
        async def send_message(self,message):
            calls.append(1)
            assert len(calls)==1, 'Second paid AI call forbidden'
            return await self.chat.send_message(message)
    monkeypatch.setattr(content,'LlmChat',CountedChat)
    monkeypatch.setattr(content.enrichment,'_list_bling_categories',AsyncMock(return_value=[]))
    monkeypatch.setattr(bling_service,'bling_request',AsyncMock(side_effect=AssertionError('All Bling IO forbidden')))
    sku='TEST_AI_REVIEW31_'+uuid.uuid4().hex
    p={'sku':sku,'raw_title':'TEST_Caderno azul','facts':{'description':'TEST_Produto sintético. Caderno de capa azul. Contém 40 folhas.','technical':{},'category':None}}
    async def scenario():
        try:
            first=await asyncio.wait_for(content.content_for(p,False),90)
            second=await content.content_for(p,False)
            saved=await content.db.dropper_content.find_one({'sku':sku},{'_id':0})
            assert first==second==saved['content'] and first['mode']=='ai' and len(calls)==1
            assert first['short'].strip() and len(first['bullets'])>0
            print('REAL AI output:',first['short'],first['bullets'])
            assert bling_service.bling_request.await_count==0
        finally:
            await content.db.dropper_content.delete_one({'sku':sku})
            assert await content.db.dropper_content.find_one({'sku':sku}) is None
            print('Own TEST_ cache cleanup verified')
    asyncio.run(scenario())