"""Extra isolated checks on the validated candidate. Never execute model tool calls."""
import asyncio
import json
import time
from pathlib import Path

import numpy as np
from capabilities import DEFAULT, coordinator_tool_for, instruction
from compare_realtime import fixture, FLASH, HERE
from provider import QwenConnection


def endpoint(pcm):
    """Exploratory causal policy. Only completed 20 ms frames influence the decision."""
    silent = active = 0
    hesitant = False
    samples = np.frombuffer(pcm + bytes(32000*2), '<i2').astype(float)
    for i, frame in enumerate(samples.reshape(-1,320)):
        if np.mean(frame**2) > 328**2:
            if active and silent >= 180:
                hesitant = True
            active += 20
            silent = 0
        elif active:
            silent += 20
            # Allow time to finish a short fragment or a previously hesitant question.
            limit = 1100 if active < 1200 or hesitant else 300
            if silent >= limit:
                return (i+1)*20 - len(pcm)//32
    raise ValueError("No speech detected")


async def ask(visible, question):
    # The "visible" arm exposes the unpruned schema. Both arms have zero actual documents.
    available = dict(knowledge=visible, memory=True)
    conn = QwenConnection(model=FLASH, vad_silence_ms=600, instructions=instruction(
        DEFAULT, has_greeted=True, available=available), tools=[coordinator_tool_for(available=available)])
    try:
        await conn.connect()
        start = time.monotonic()
        await conn.send('conversation.item.create',item=dict(type='message',role='user',
            content=[dict(type='input_text',text=question)]))
        await conn.send('response.create',response=dict(modalities=['audio','text']))
        calls = []
        resumed = False
        while True:
            event = await conn.receive()
            kind = event['type']
            if kind == 'response.function_call_arguments.done':
                fields = json.loads(event.get('arguments') or '{}')
                print('CALL', int(visible), *[k for k in ('knowledge_query','memory_query','web_query','mcp_tool')
                                             if fields.get(k)], flush=True)
                calls.append(event['call_id'])
            elif kind == 'response.done':
                if not calls or resumed:
                    raise ValueError('no audio')
                # Simulated empty result only. Do not dispatch to a real router, DB or business tool.
                for call in calls:
                    await conn.send('conversation.item.create',item=dict(type='function_call_output',
                        call_id=call,output=json.dumps(dict(coordinated=True,knowledge=dict(status='empty',matches=[]),
                        attendance=dict(ok=False,executed=False),memory=dict(matches=[]),web=dict(summary='')))))
                resumed = True
                await conn.send('response.create',response=dict(modalities=['audio','text'],tool_choice='none'))
            elif kind == 'response.audio.delta' and event.get('delta'):
                return len(calls), round(1000*(time.monotonic()-start))
    finally:
        await conn.close()


async def main():
    assert not Path('/formal/activated.json').exists() and HERE.name == 'speed'
    for raw in (False, True):
        for i in range(5):
            print('DYN',int(raw),i,endpoint(fixture(i,raw=raw)),flush=True)
    questions = ['为什么天空是蓝色的？', '用一句话鼓励我吧。',
                 '请查一下内部知识库里的示例馆成立时间。',
                 '内部业务资料里记录了哪些获奖项目？',
                 '请查知识库，示例馆有几名成员？',
                 '上次聊天时我告诉过你我喜欢什么饮料？请查询我的个人记忆。']
    for batch in range(2):
        for i, question in enumerate(questions):
            for visible in ((True,False) if (batch+i)%2==0 else (False,True)):
                try:
                    calls, ms = await asyncio.wait_for(ask(visible, question),12)
                    print('GATE',batch,i,int(visible),calls,ms,flush=True)
                except Exception as exc:
                    print('FAIL',batch,i,int(visible),type(exc).__name__,flush=True)


if __name__=='__main__':
    asyncio.run(main())
