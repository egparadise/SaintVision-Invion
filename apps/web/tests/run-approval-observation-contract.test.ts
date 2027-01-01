import Ajv2020 from 'ajv/dist/2020.js';
import addFormats from 'ajv-formats';
import { readFileSync } from 'node:fs';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fetchObservedApprovals, fetchObservedRuns } from '../src/shared/api/runApprovalObservation';
import { apiClient } from '../src/shared/api/client';

vi.mock('../src/shared/api/client', () => ({ apiClient: vi.fn() }));
const api = vi.mocked(apiClient);
const schemaUrl = new URL('../../../contracts/v1alpha1/core.schema.json', import.meta.url);
const schema = JSON.parse(readFileSync(schemaUrl, 'utf8'));
const ajv = new Ajv2020({ allErrors: true });
addFormats(ajv);
ajv.addSchema(schema);
const validateRunPage = ajv.compile({ $ref: `${schema.$id}#/$defs/ControlRunPage` });
const validateApprovalPage = ajv.compile({ $ref: `${schema.$id}#/$defs/ApprovalPage` });
const readFixture = (name: string) => JSON.parse(readFileSync(new URL(`../../../contracts/fixtures/${name}`, import.meta.url), 'utf8'));

describe('run and approval observation response contract fixtures', () => {
  beforeEach(() => api.mockReset());

  it('validates the shared run and approval fixtures against canonical backend schemas', () => {
    const runPage = readFixture('control-run-page-response.json');
    const approvalPage = readFixture('approval-page-response.json');
    expect(validateRunPage(runPage), JSON.stringify(validateRunPage.errors)).toBe(true);
    expect(validateApprovalPage(approvalPage), JSON.stringify(validateApprovalPage.errors)).toBe(true);
  });

  it.each([
    ['control-run-page-response.json', validateRunPage],
    ['approval-page-response.json', validateApprovalPage],
  ])('rejects a shared %s fixture with a missing page cursor', (filename, validate) => {
    const changed = readFixture(filename);
    delete changed.nextCursor;
    expect(validate(changed)).toBe(false);
  });

  it('maps the shared run fixture and uses the project-scoped route', async () => {
    const fixture = readFixture('control-run-page-response.json');
    api.mockResolvedValue(fixture);
    const projectId = fixture.items[0].projectId;
    const result = await fetchObservedRuns(projectId);
    expect(result).toEqual([{ id: 'run_01ARZ3NDEKTSV4RRFFQ69G5FAV', projectId: 'prj_01ARZ3NDEKTSV4RRFFQ69G5FAV', state: 'awaiting_approval', version: 3, attempt: 1, createdAt: '2026-09-21T03:04:05+00:00', retryOfRunId: 'run_01ARZ3NDEKTSV4RRFFQ69G5FAA' }]);
    expect(api).toHaveBeenCalledWith(`/v1/projects/${projectId}/runs`);
  });

  it('takes a Run without them as neither a retry nor dated, and rejects malformed ones', async () => {
    const page = readFixture('control-run-page-response.json');
    const { createdAt, retryOfRunId, ...plain } = page.items[0];
    const read = async (extra: object) => {
      api.mockResolvedValue({ ...page, items: [{ ...plain, ...extra }] });
      const [run] = await fetchObservedRuns(plain.projectId);
      return [run!.createdAt, run!.retryOfRunId];
    };
    expect(await read({})).toEqual([undefined, undefined]);
    expect(await read({ createdAt, retryOfRunId: null })).toEqual([createdAt, undefined]);
    await expect(read({ retryOfRunId: 7 })).rejects.toThrow('Run 관측 계약 불일치');
    await expect(read({ createdAt: 'yesterday' })).rejects.toThrow('Run 관측 계약 불일치');
  });

  it.each([
    ['approvals', 'approval-page-response.json', 'approvalId', fetchObservedApprovals],
    ['runs', 'control-run-page-response.json', 'runId', fetchObservedRuns],
  ] as const)('reads every %s page, because the newest entries are on the last one', async (path, file, id, read) => {
    const first = readFixture(file);
    const last = readFixture(file);
    last.items[0][id] = last.items[0][id].slice(0, -1) + 'Z';
    api.mockResolvedValueOnce({ ...first, nextCursor: first.items[0][id] }).mockResolvedValueOnce(last);
    const projectId = first.items[0].projectId;
    expect((await read(projectId)).map((item) => item.id)).toEqual([first.items[0][id], last.items[0][id]]);
    expect(api.mock.calls[1][0]).toBe(`/v1/projects/${projectId}/${path}?limit=200&after=${first.items[0][id]}`);

    api.mockReset();
    api.mockResolvedValue({ ...first, nextCursor: first.items[0][id] });
    await expect(read(projectId)).rejects.toThrow('응답 형식 불일치');
  });

  it('maps who approved, in order, and rejects a malformed list', async () => {
    const page = readFixture('approval-page-response.json');
    const read = async (approvedBy: unknown) => {
      page.items[0].approvedBy = approvedBy;
      api.mockResolvedValue(page);
      const [item] = await fetchObservedApprovals(page.items[0].projectId);
      return [item!.votesObserved, item!.firstApprovedBy, item!.secondApprovedBy];
    };
    expect(await read([])).toEqual([true, undefined, undefined]);
    expect(await read(['usr_b'])).toEqual([true, 'usr_b', undefined]);
    expect(await read(['usr_b', 'usr_a'])).toEqual([true, 'usr_b', 'usr_a']);
    expect(validateApprovalPage(page)).toBe(true);
    await expect(read('usr_b')).rejects.toThrow('승인 관측 계약 불일치');
  });

  it('maps the shared approval fixture and uses the project-scoped route', async () => {
    const fixture = readFixture('approval-page-response.json');
    api.mockResolvedValue(fixture);
    const projectId = fixture.items[0].projectId;
    const result = await fetchObservedApprovals(projectId);
    expect(result).toEqual([{
      id: 'apr_01ARZ3NDEKTSV4RRFFQ69G5FAV',
      projectId: 'prj_01ARZ3NDEKTSV4RRFFQ69G5FAV',
      runId: 'run_01ARZ3NDEKTSV4RRFFQ69G5FAV',
      requestedBy: 'usr_contract_requester',
      actionDigest: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
      requiredApprovals: 1,
      status: 'pending',
      expiresAt: '2026-09-21T08:00:00+00:00',
      boundRunVersion: 3,
      policyReason: 'policy-v1',
    }]);
    expect(api).toHaveBeenCalledWith(`/v1/projects/${projectId}/approvals`);
  });

  it('rejects malformed page envelopes before mapping rows', async () => {
    api.mockResolvedValue({ items: [], nextCursor: 17 });
    await expect(fetchObservedRuns('prj_contract')).rejects.toThrow('Run 응답 형식 불일치');
    api.mockResolvedValue({ items: [], nextCursor: false });
    await expect(fetchObservedApprovals('prj_contract')).rejects.toThrow('승인 응답 형식 불일치');
  });
});
