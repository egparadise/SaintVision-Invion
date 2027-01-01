// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createElement, act } from 'react';
import { createRoot } from 'react-dom/client';
import { Login } from '../src/features/auth/Login';
import * as session from '../src/features/auth/session';
import { apiClient } from '../src/shared/api/client';
import * as client from '../src/shared/api/client';
import { signInForDraft } from '../src/features/auth/session';
import { clearDrafts, draftScope, keepDraft, readDraft, withDrafts } from '../src/features/editor/editorDrafts';
import { trackStudio, suspendEdits, hasSuspendedEdits, forgetEdits, resumeEdits, takeStudio } from '../src/features/editor/expiryDrafts';

const owner = JSON.stringify(['issuer', 'tenant', 'one']);
const scope = draftScope('project', 'run', 'checkout', 'workspace');
const draft = {project:'project', workspace:'workspace', files:[{path:'script.py',name:'script.py',content:'text'}],
  base:{}, path:'another.py', objective:'goal', active:'script.py'};

function expire() {
  trackStudio(draft);
  keepDraft(scope,'script.py',{content:'mine',baseSha256:'initial'});
  suspendEdits(owner);
  expect(hasSuspendedEdits()).toBe(true);
  expect(takeStudio('project','workspace')).toBeUndefined();
  expect(readDraft(scope,'script.py')).toBeUndefined();
}

function permission(allowed = true) {
  return vi.spyOn(client,'apiClient').mockResolvedValue({projectId:'project',canRequest:allowed});
}

afterEach(() => { forgetEdits(); clearDrafts(); vi.restoreAllMocks(); });

describe('expiration and in-memory edits', () => {
  it('never prompts for a separate window without drafts', () => {
    suspendEdits(owner);
    expect(hasSuspendedEdits()).toBe(false);
  });
  it('can retry a blocked window without a request or lost draft', async () => {
    expire();
    vi.spyOn(window,'open').mockReturnValue(null);
    permission();
    await expect(signInForDraft()).rejects.toThrow('차단');
    expect(apiClient).not.toHaveBeenCalled();
    await resumeEdits(owner);
    expect(takeStudio('project','workspace')).toEqual(draft);
  });
  it('rechecks once per project, keeps the original base and consumes only the exact workspace', async () => {
    expire();
    const read = permission();
    await resumeEdits(owner);
    expect(read).toHaveBeenCalledTimes(1);
    expect(read.mock.calls[0][0]).toBe('/v1/projects/project/permission');
    expect(takeStudio('project','other')).toBeUndefined();
    expect(takeStudio('other','workspace')).toBeUndefined();
    expect(takeStudio('project','workspace')).toEqual(draft);
    expect(takeStudio('project','workspace')).toBeUndefined();
    expect(withDrafts(scope, [{path:'script.py',name:'script.py',content:'changed',language:'python',etag:'modified',isDirty:false}])[0])
      .toMatchObject({content:'mine',conflict:'changed'});
    expect(withDrafts(scope, [])[0]).toMatchObject({content:'mine',conflict:'deleted'});
  });
  it.each(['closed','denied','wrong-state'])('keeps drafts when the window returns %s', async outcome => {
    expire();
    const config = {clientId:'portal',issuer:'https:'+'//login.example.test/realms/sample'};
    const win = window as Window & {__SAINTVISION_CONFIG__?:typeof config};
    win.__SAINTVISION_CONFIG__=config;
    const loginWindow = {
      closed: false,
      close() { this.closed=true; },
      location: { href:'about:blank', replace(url: string) {
        const query = new URL(url).searchParams;
        if (outcome==='closed') { loginWindow.close(); return; }
        const target = new URL(query.get('redirect_uri')!);
        target.searchParams.set('state',outcome==='wrong-state'?'other':query.get('state')!);
        target.searchParams.set('error','access_denied');
        this.href=target.href;
      }},
    };
    const open=vi.spyOn(window,'open').mockReturnValue(loginWindow as unknown as Window);
    try {
      await expect(signInForDraft()).rejects.toThrow(outcome==='denied'?'인증 제공자':'로그인 창');
      expect(open).toHaveBeenCalledTimes(1);
      expect(loginWindow.closed).toBe(true);
      expect(hasSuspendedEdits()).toBe(true);
      expect(sessionStorage.getItem('saintvision.oauth.transaction')).toBeNull();
      permission();
      await resumeEdits(owner);
      expect(takeStudio('project','workspace')).toEqual(draft);
    } finally {
      delete win.__SAINTVISION_CONFIG__;
    }
  });
  it.each([401, 500, 503])('keeps the draft locked on temporary error %s', async status => {
    expire();
    const read = permission().mockRejectedValueOnce({problem:{status}});
    await expect(resumeEdits(owner)).rejects.toThrow('잠겨');
    expect(hasSuspendedEdits()).toBe(true);
    expect(takeStudio('project','workspace')).toBeUndefined();
    await resumeEdits(owner);
    expect(read).toHaveBeenCalledTimes(2);
    expect(takeStudio('project','workspace')).toEqual(draft);
  });
  it('ignores late unauthorized responses and pauses old work after expiry', async () => {
    let finish!: (response: Response) => void;
    const pending=new Promise<Response>(resolve=>{ finish=resolve; });
    const request = vi.spyOn(globalThis,'fetch').mockReturnValue(pending);
    const reset = vi.fn();
    client.onUnauthorized(reset);
    try {
      client.setAuthToken('initial');
      const result=apiClient('/v1/projects').catch(()=>null);
      client.clearAuthToken();
      client.pauseExpiredRequests();
      await expect(apiClient('/v1/projects')).rejects.toThrow('만료');
      expect(request).toHaveBeenCalledTimes(1);
      client.setAuthToken('later');
      finish(new Response('{}',{status:401}));
      await result;
      expect(reset).not.toHaveBeenCalled();
      expect(client.getAuthToken()).toBe('later');
    } finally {
      client.clearAuthToken();
      client.onUnauthorized(null);
    }
  });
  it.each([null, 'other issuer', 'other tenant', 'other account'])('drops on owner change %s', async other => {
    expire();
    const read = permission();
    await resumeEdits(other);
    await resumeEdits(owner);
    expect(read).not.toHaveBeenCalled();
    expect(takeStudio('project','workspace')).toBeUndefined();
    expect(readDraft(scope,'script.py')).toBeUndefined();
  });
  it('drops both on permission loss even if later granted', async () => {
    expire();
    permission(false);
    await resumeEdits(owner);
    expect(hasSuspendedEdits()).toBe(false);
    expect(takeStudio('project','workspace')).toBeUndefined();
    expect(readDraft(scope,'script.py')).toBeUndefined();
  });
  it.each(['unmount','logout','both'])('never commits an invalidated sign-in after %s',async mode=>{
    Object.assign(globalThis,{IS_REACT_ACT_ENVIRONMENT:true});
    expire();
    const win=window as Window & {__SAINTVISION_CONFIG__?:object};
    win.__SAINTVISION_CONFIG__={issuer:'https:'+'//login.example.test/realms/sample', clientId:'portal'};
    forgetEdits();
    trackStudio(draft);
    suspendEdits(JSON.stringify([(win.__SAINTVISION_CONFIG__ as {issuer:string}).issuer,'tenant','one']));
    const complete=vi.fn();
    const commit=vi.spyOn(session,'commitSession');
    vi.spyOn(session,'signInForDraft').mockResolvedValue({user:{id:'one',tenantId:'tenant',name:'one',role:''},token:'sample',expiresAt:Date.now()/1000+120});
    let finish!: (value:unknown)=>void;
    const pending=new Promise(resolve=>{finish=resolve;});
    const check=vi.spyOn(client,'apiClient').mockReturnValue(pending);
    const parent=document.createElement('div');
    const root=createRoot(parent);
    await act(async()=>root.render(createElement(Login,{onLoginSuccess:complete})));
    await act(async()=>{parent.querySelectorAll('button')[1].click();});
    expect(check).toHaveBeenCalledTimes(1);
    if(mode!=='unmount') {forgetEdits();client.clearAuthToken();}
    if(mode!=='logout') await act(async()=>root.unmount());
    await act(async()=>finish({projectId:'project',canRequest:true}));
    expect(complete).not.toHaveBeenCalled();
    expect(commit).not.toHaveBeenCalled();
    if(mode==='logout') await act(async()=>root.unmount());
    delete win.__SAINTVISION_CONFIG__;
  });
  it('does not restore after logout during a permission read', async () => {
    expire();
    permission();
    const read=resumeEdits(owner);
    forgetEdits();
    await read;
    expect(takeStudio('project','workspace')).toBeUndefined();
    expect(readDraft(scope,'script.py')).toBeUndefined();
  });
});
