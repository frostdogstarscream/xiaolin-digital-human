"""Provider-scoped microphone event ownership. Never infer the active input from arrival order."""


def input_key(event):
    key=event.get('item_id')
    return key if isinstance(key,str) and 0<len(key)<=256 else None


def register(inputs,key,turn):
    if key:
        inputs[key]=turn
    if len(inputs)>128:
        for old in list(inputs)[:-64]:
            inputs.pop(old,None)


def accept(session,event,phase):
    turn=session.inputs.get(input_key(event))
    if not turn or turn.get('source')!='voice':
        return None
    if phase=='stop' and (turn is not session.turn or turn.get('cancelled')
                          or turn.get('completed') or 'speech_stop_at' in turn):
        return None
    if phase=='asr':
        if turn.get('asr_received'):
            return None
        turn['asr_received']=True
    return turn
