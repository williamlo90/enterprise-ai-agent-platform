import {useEffect,useState} from 'react';
import type {Decoder} from '../api/transport';
import {ApiFailure} from '../api/failure';
import {useWorkspace} from './workspace-hooks';
interface Snapshot<T>{scope:string;data?:T;error?:ApiFailure;refreshing:boolean;until:number}
// A request revision is transport state, not the identity of a mounted view.
// Keep verified content while revalidating this exact scope. Failures and
// authority/path changes still discard private data; obsolete responses never win.
export function useScopedRead<T>(path:string|null,decode:Decoder<T>,revision:number){
 const {api,stamp}=useWorkspace();const scope=stamp.generation+':'+stamp.binding+':'+path;
 const [snapshot,setSnapshot]=useState<Snapshot<T>>();const [clock,setClock]=useState(0);
 useEffect(()=>{if(path===null)return;let active=true;const controller=new AbortController();
  setSnapshot(previous=>({scope,data:previous?.scope===scope?previous.data:undefined,refreshing:true,until:0}));
  void api.resourceRead({path,decode},stamp,controller.signal).then(data=>{if(active)setSnapshot({scope,data,refreshing:false,until:0});}).catch((error:unknown)=>{if(!active||controller.signal.aborted)return;const failure=error instanceof ApiFailure?error:new ApiFailure('unavailable');setSnapshot({scope,error:failure,refreshing:false,until:Date.now()+(failure.retryAfterMs??0)});});
  return()=>{active=false;controller.abort();};
 },[api,stamp,path,decode,revision,scope]);
 const current=snapshot?.scope===scope?snapshot:undefined;const until=current?.until??0;
 useEffect(()=>{if(until){const timer=setTimeout(()=>setClock(Date.now()),Math.max(0,until-Date.now()));return()=>clearTimeout(timer);}},[until]);
 return {data:current?.data,error:current?.error,loading:path!==null&&current?.data===undefined&&!current?.error,refreshing:current?.refreshing??false,cooling:until>clock};
}
