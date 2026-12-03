import {useCallback,useEffect,useRef,useState} from 'react';
import {ApiFailure} from '../../api/failure';
import type {Decoder} from '../../api/transport';
import {useWorkspace} from '../workspace-hooks';

interface Snapshot<T> {scope:string;data?:T;error?:ApiFailure;loading:boolean;masked:boolean;cycle:number;retryAt:number}
// A full visible page is revalidated, never merely its last sequence. One cycle
// at a time; lifecycle bursts coalesce, and a cancelled cycle cannot restore data.
export function useLiveHistory<T>(path:string,decode:Decoder<T>,load?:(signal?:AbortSignal)=>Promise<T>) {
  const {api,stamp}=useWorkspace();const scope=stamp.generation+':'+stamp.binding+':'+path;
  const [state,setState]=useState<Snapshot<T>>();const [clock,setClock]=useState(0);
  const refreshRef=useRef<()=>void>(()=>{});
  useEffect(()=>{
    let alive=true,busy=false,again=false,cycle=0,retryAt=0,suspended=false,retained:T|undefined;
    let controller:AbortController|undefined,timer:ReturnType<typeof setTimeout>|undefined,slow:ReturnType<typeof setTimeout>|undefined;
    const available=()=>document.visibilityState!=='hidden'&&navigator.onLine;
    const emit=(value:Omit<Snapshot<T>,'scope'|'cycle'|'retryAt'>)=>{if(alive)setState({...value,scope,cycle,retryAt});};
    const pause=()=>{suspended=true;again=false;clearTimeout(timer);clearTimeout(slow);controller?.abort();emit({data:retained,loading:false,masked:true});};
    async function read(mask=false) {
      if(!alive||!available()||Date.now()<retryAt)return;
      clearTimeout(timer);
      if(busy){again=true;if(mask){retained=undefined;emit({loading:true,masked:true});controller?.abort();}return;}
      busy=true;again=false;const current=new AbortController();controller=current;
      if(mask)retained=undefined;emit({data:retained,loading:!retained,masked:suspended||!retained});
      // Background latency never replaces an already verified page with a loader.
      try{
        const data=await (load?load(current.signal):api.resourceRead({path,decode},stamp,current.signal));
        if(!alive||current.signal.aborted||!available())return;
        if(retained===undefined||JSON.stringify(retained)!==JSON.stringify(data)){retained=data;cycle++;}retryAt=0;suspended=false;emit({data:retained,loading:false,masked:false});
        // Runs own their bounded status polling. Idle history is not reloaded on a timer.
      }catch(error){
        if(!alive||current.signal.aborted)return;
        const failure=error instanceof ApiFailure?error:new ApiFailure('unavailable');retained=undefined;
        retryAt=Date.now()+(failure.retryAfterMs??(failure.status===429?15000:0));emit({error:failure,loading:false,masked:true});
      }finally{
        clearTimeout(slow);busy=false;
        if(alive&&again&&available()){again=false;queueMicrotask(()=>{void read();});}
      }
    }
    const refresh=()=>{void read();};
    const resume=()=>{void read(false);};
    const visibility=()=>{if(available())resume();else pause();};
    window.addEventListener('focus',resume);window.addEventListener('online',resume);
    document.addEventListener('visibilitychange',visibility);
    refreshRef.current=refresh;
    const unsubscribe=api.subscribeInvalidation(pause);void read();
    return()=>{alive=false;clearTimeout(timer);clearTimeout(slow);controller?.abort();unsubscribe();window.removeEventListener('focus',resume);window.removeEventListener('online',resume);document.removeEventListener('visibilitychange',visibility);};
  },[api,stamp,path,decode,scope,load]);
  const current=state?.scope===scope?state:undefined;const retryAt=current?.retryAt??0;
  useEffect(()=>{if(retryAt){const timer=setTimeout(()=>setClock(Date.now()),Math.max(0,retryAt-Date.now()));return()=>clearTimeout(timer);}},[retryAt]);
  const refresh=useCallback(()=>refreshRef.current(),[]);
  return {data:current?.data,error:current?.error,loading:current?.loading??true,masked:current?.masked??true,identity:scope+':'+(current?.cycle??0),cycle:current?.cycle??0,retryBlocked:retryAt>clock,refresh};
}
