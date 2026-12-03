import type {ReactNode} from 'react';
import {act,cleanup,renderHook,waitFor} from '@testing-library/react';
import {afterEach,expect,it,vi} from 'vitest';
import {ApiCoordinator} from '../../src/app/api-coordinator';
import {ApiTransport} from '../../src/api/transport';
import {WorkspaceProvider} from '../../src/features/workspace';
import {useStatusPoll} from '../../src/features/use-status-poll';
import {fixture,json} from './api-fixtures';
afterEach(()=>{cleanup();vi.restoreAllMocks();});
const decode=(v:unknown)=>v as {state:string};const terminal=(v:{state:string})=>v.state==='completed';
it('keeps completed results through focus and tab changes but clears them on authority invalidation',async()=>{
 let reads=0;const api=new ApiCoordinator(new ApiTransport(async path=>path.endsWith('/me')?json(fixture()):(reads++,json({state:'completed'},200,{'X-EAI-Context-Binding':'a'.repeat(64)}))),{request:async(_n,_o,w)=>w()});const stamp=await api.bootstrap();
 const wrapper=({children}:{children:ReactNode})=><WorkspaceProvider api={api} stamp={stamp}>{children}</WorkspaceProvider>;
 const h=renderHook(()=>useStatusPoll('/api/v1/runs/77777777-7777-4777-8777-777777777777',decode,terminal),{wrapper});await waitFor(()=>expect(h.result.current.phase).toBe('terminal'));const data=h.result.current.data;
 const visibility=vi.spyOn(document,'visibilityState','get');visibility.mockReturnValue('hidden');act(()=>document.dispatchEvent(new Event('visibilitychange')));visibility.mockReturnValue('visible');act(()=>{document.dispatchEvent(new Event('visibilitychange'));window.dispatchEvent(new Event('focus'));});expect(h.result.current.data).toBe(data);expect(h.result.current.phase).toBe('terminal');expect(reads).toBe(1);
 act(()=>api.invalidate());expect(h.result.current.data).toBeUndefined();h.unmount();api.dispose();
});
