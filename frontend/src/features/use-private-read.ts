import type {Decoder} from '../api/transport';
import {useScopedRead} from './use-scoped-read';
// Explicit read revisions share stable, scope-bound presentation with resources.
export function usePrivateRead<T>(path:string|null,decode:Decoder<T>,request:number){return useScopedRead(path,decode,request);}
