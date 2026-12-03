import {act,cleanup,render,screen} from '@testing-library/react';
import {afterEach,expect,it} from 'vitest';
import {ApiCoordinator} from '../../src/app/api-coordinator';
import {ApiTransport} from '../../src/api/transport';
import {WorkspaceProvider} from '../../src/features/workspace';
import {useResource} from '../../src/features/workspace-hooks';
import {fixture,json} from './api-fixtures';
afterEach(cleanup);
const decode=(v:unknown)=>v;
function View(){const r=useResource('/api/v1/conversations',decode);return <>{r.loading?<p>Loading</p>:r.data!==undefined?<input aria-label="Draft" defaultValue="unsent"/>:<p>Unavailable</p>}<button onClick={r.refresh}>Refresh</button></>;}
it('keeps the same mounted input during a slow background refresh, and removes it on rejection',async()=>{
 let held=false,release!:(r:Response)=>void;
 const api=new ApiCoordinator(new ApiTransport(async path=>path.endsWith('/me')?json(fixture()):held?new Promise(resolve=>{release=resolve;}):json({items:[]},200,{'X-EAI-Context-Binding':'a'.repeat(64)})),{request:async(_n,_o,w)=>w()});const stamp=await api.bootstrap();
 render(<WorkspaceProvider api={api} stamp={stamp}><View/></WorkspaceProvider>);const input=await screen.findByLabelText('Draft');held=true;
 await act(async()=>{screen.getByText('Refresh').click();});expect(screen.getByLabelText('Draft')).toBe(input);expect(screen.queryByText('Loading')).toBeNull();
 await act(async()=>release(json({error:{code:'forbidden'}},403,{'X-EAI-Context-Binding':'a'.repeat(64)})));expect(screen.queryByLabelText('Draft')).toBeNull();api.dispose();
});
