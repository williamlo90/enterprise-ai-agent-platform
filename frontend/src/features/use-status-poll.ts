import { useEffect,useState } from 'react';
import type { Decoder } from '../api/transport';
import { useWorkspace } from './workspace-hooks';
import { startStatusPoll } from './status-poll';
import type { PollState } from './status-poll';

export function useStatusPoll<T>(path:string,decode:Decoder<T>,terminal:(data:T)=>boolean) {
  const {api,stamp}=useWorkspace();const [revision,setRevision]=useState(0);
  const identity=`${stamp.generation}:${stamp.binding}:${path}`;
  const [snapshot,setSnapshot]=useState<{identity:string;state:PollState<T>}>();
  const [clock,setClock]=useState(0);
  useEffect(() => {
    let finished=false;
    const poll=startStatusPoll((signal)=>api.resourceRead({path,decode},stamp,signal),terminal,state=>{finished=state.phase==='terminal';setSnapshot(previous=>({identity,state:['loading','paused'].includes(state.phase)&&state.data===undefined?{...state,data:previous?.identity===identity?previous.state.data:undefined}:state}));});
    const resume=() => {if (!finished && document.visibilityState!=='hidden' && navigator.onLine) setRevision(value=>value+1);};
    const hidden=() => {if (document.visibilityState==='hidden'){if(!finished)poll.pause();}else resume();};
    const offline=() => {if(!finished)poll.pause();};
    const unsubscribe=api.subscribeInvalidation(()=>{poll.stop();setSnapshot({identity,state:{phase:'paused'}});});
    document.addEventListener('visibilitychange',hidden);window.addEventListener('offline',offline);window.addEventListener('focus',resume);window.addEventListener('online',resume);
    return () => {poll.stop();unsubscribe();document.removeEventListener('visibilitychange',hidden);window.removeEventListener('offline',offline);window.removeEventListener('focus',resume);window.removeEventListener('online',resume);};
  },[api,stamp,path,decode,terminal,identity,revision]);
  const state:PollState<T>=snapshot?.identity===identity?snapshot.state:{phase:'loading'};
  const retryAt=state.retryAt ?? 0;
  useEffect(() => {if (retryAt) {const timer=setTimeout(() => setClock(Date.now()),Math.max(0,retryAt-Date.now()));return () => clearTimeout(timer);}},[retryAt]);
  const retryBlocked=retryAt>clock;
  return {...state,retryBlocked,refresh:() => {if (Date.now()>=retryAt) setRevision((value) => value+1);}};
}
