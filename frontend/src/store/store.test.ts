import { beforeEach, describe, expect, it } from 'vitest';
import { fixturePV, mockApi, seedStore, tick } from '@/test/helpers';
import { currentResult, resultFrom, setPV, useApp } from './app';
import { alignLineSequence, clearUnitManual, redo, setUnitLock, setUnitTimes, undo } from './edits';
import { stepStatus } from './steps';

const unit = () => currentResult()!.units[0];

function unitResponder(calls: { method: string; url: string; body: any }[]) {
  // behave like the server: return the unit with the requested manual state
  return (call: { url: string; body: any; method: string }) => {
    const u = structuredClone(currentResult()!.units.find((x) => call.url.includes(`/units/${x.unit_id}`))!);
    calls.length;
    if (call.url.endsWith('/restore')) {
      u.manual = call.body.manual;
    } else if (call.method === 'DELETE') {
      u.manual = null;
    } else if (call.url.endsWith('/lock')) {
      u.manual = { ...(u.manual ?? { start_ms: u.start_ms, end_ms: u.end_ms, at: '', note: '' }), locked: call.body.locked };
    } else {
      u.manual = { start_ms: call.body.start_ms, end_ms: call.body.end_ms, locked: true, at: '', note: '' };
    }
    u.start_ms = u.manual ? u.manual.start_ms : u.model_start_ms;
    u.end_ms = u.manual ? u.manual.end_ms : u.model_end_ms;
    return u;
  };
}

describe('result selection', () => {
  it('selects the active result and merges fresh stale flags', () => {
    const pv = seedStore('review');
    expect(useApp.getState().resultId).toBe(pv.project.active_result_id);
    const stale = pv.view.results.find((r) => r.stale)!;
    expect(resultFrom(pv, stale.id)!.stale).toBe(true);
  });

  it('keeps the chosen result while the active one is unchanged', () => {
    const pv = seedStore('review');
    const other = pv.project.results.find((r) => r.id !== pv.project.active_result_id)!;
    useApp.setState({ resultId: other.id });
    setPV(fixturePV());
    expect(useApp.getState().resultId).toBe(other.id);
  });
});

describe('manual edits with undo/redo', () => {
  beforeEach(() => seedStore('review'));

  it('aligns a whole line in one saved request and one undo step', async () => {
    const r = currentResult()!;
    const lineId = r.units[0].line_id;
    const units = r.units.filter((u) => u.line_id === lineId);
    const startMs = units[0].start_ms! + 100;
    // Legacy results could have a dormant manual time different from the displayed one.
    units[1].manual = { start_ms: 500, end_ms: 800, locked: false, at: '', note: '' };
    units[2].manual = { ...units[1].manual, locked: true };
    const other = r.units.find((u) => u.line_id !== lineId)!;
    const aligned = units.map((u) => ({
      ...structuredClone(u),
      start_ms: u.start_ms! + 100,
      end_ms: u.end_ms! + 100,
      manual: { start_ms: u.start_ms! + 100, end_ms: u.end_ms! + 100, locked: true, at: '', note: '一键对齐' },
    }));
    const line = {
      ...r.lines.find((x) => x.line_id === lineId)!,
      start_ms: startMs,
      end_ms: Math.max(...aligned.map((u) => u.end_ms!)),
    };
    const api = mockApi({
      [`POST /api/projects/${useApp.getState().pid}/results/${r.id}/lines/${lineId}/align-sequence`]: () => ({
        units: aligned,
        low_confidence_unit_ids: [other.unit_id],
        lines: [line, { ...r.lines[1], flags: ['line_overlap'] }, ...r.lines.slice(2)],
        issues: [{ code: 'line_overlap', line_id: r.lines[1].line_id }],
      }),
      [`POST /api/projects/${useApp.getState().pid}/results/${r.id}/lines/${lineId}/restore`]: () => ({
        units, lines: r.lines, issues: r.issues, low_confidence_unit_ids: [],
      }),
    });

    await alignLineSequence(lineId, startMs, r.id);

    expect(api.find('POST', '/align-sequence')[0].body).toEqual({ start_ms: startMs });
    expect(currentResult()!.units.filter((u) => u.line_id === lineId).map((u) => u.start_ms))
      .toEqual(aligned.map((u) => u.start_ms));
    expect(currentResult()!.issues.some((i) => i.line_id === lineId)).toBe(false);
    expect(useApp.getState().undo.at(-1)).toMatchObject({
      label: '一键对齐整行',
      items: aligned.map((u) => expect.objectContaining({ uid: u.unit_id, after: u.manual })),
    });
    expect(currentResult()!.lines[1].flags).toContain('line_overlap');
    const flags = () => currentResult()!.units.find((u) => u.unit_id === other.unit_id)!.flags;
    expect(flags()).toContain('low_confidence');
    await undo();
    expect(flags()).not.toContain('low_confidence');
    expect(api.find('POST', '/restore')).toHaveLength(1);
    const manuals = api.find('POST', '/restore')[0].body.manuals;
    expect(manuals[units[1].unit_id]).toBeNull();
    expect(manuals[units[2].unit_id]).toMatchObject({
      start_ms: units[2].start_ms, end_ms: units[2].end_ms, locked: true,
    });
    expect(manuals[units[0].unit_id]).toEqual(units[0].manual);
    expect(currentResult()!.issues).toEqual(r.issues);
    expect(currentResult()!.lines).toEqual(r.lines);
    await redo();
    expect(api.find('POST', '/restore')[1].body.manuals).toEqual(Object.fromEntries(aligned.map((u) => [u.unit_id, u.manual])));

  });

  it('edit → undo → redo goes through the server and restores exact states', async () => {
    const calls: any[] = [];
    const respond = unitResponder(calls);
    const api = mockApi({ 'PUT /api/': respond, 'POST /api/': respond });
    const u0 = unit();
    const before = u0.manual;

    await setUnitTimes(u0.unit_id, 1975, 2120);
    expect(api.find('PUT', `/units/${u0.unit_id}`)[0].body).toEqual({ start_ms: 1975, end_ms: 2120, locked: true });
    expect(unit().start_ms).toBe(1975);
    expect(useApp.getState().undo).toHaveLength(1);

    await undo();
    expect(api.find('POST', '/restore').at(-1)!.body).toEqual({ manual: before });
    expect(unit().start_ms).toBe(before ? before.start_ms : u0.model_start_ms);
    expect(useApp.getState().redo).toHaveLength(1);

    await redo();
    expect(unit().start_ms).toBe(1975);
    expect(useApp.getState().undo).toHaveLength(1);
    expect(useApp.getState().redo).toHaveLength(0);
  });

  it('a new edit clears the redo stack', async () => {
    const respond = unitResponder([]);
    mockApi({ 'PUT /api/': respond, 'POST /api/': respond });
    const id = unit().unit_id;
    await setUnitTimes(id, 1900, 2100);
    await undo();
    await setUnitTimes(id, 1950, 2100);
    expect(useApp.getState().redo).toHaveLength(0);
  });

  it('lock and clear are undoable too', async () => {
    const respond = unitResponder([]);
    mockApi({ 'POST /api/': respond, 'DELETE /api/': respond });
    const id = unit().unit_id;
    await setUnitLock(id, false);
    await clearUnitManual(id);
    expect(useApp.getState().undo).toHaveLength(2);
    expect(unit().manual).toBeNull();
  });

  it('line range follows unit edits', async () => {
    const respond = unitResponder([]);
    mockApi({ 'PUT /api/': respond });
    const u = unit();
    await setUnitTimes(u.unit_id, 1500, u.end_ms);
    const line = currentResult()!.lines.find((l) => l.line_id === u.line_id)!;
    expect(line.start_ms).toBe(1500);
  });

  it('a failed edit reports an error and does not push undo', async () => {
    mockApi({});
    await setUnitTimes(unit().unit_id, 1, 2);
    await tick();
    expect(useApp.getState().undo).toHaveLength(0);
    expect(useApp.getState().toasts.at(-1)?.kind).toBe('error');
  });
});

describe('step status', () => {
  it('reflects project state', () => {
    const pv = fixturePV();
    const none = new Set<string>();
    expect(stepStatus('input', pv, none).state).toBe('done');
    expect(stepStatus('calibrate', pv, none).state).toBe('done');
    expect(stepStatus('align', pv, new Set(['align'])).state).toBe('running');
    pv.project.mode = 'plain';
    expect(stepStatus('calibrate', pv, none).state).toBe('skipped');
    pv.project.lyrics.lines = [];
    expect(stepStatus('input', pv, none).state).toBe('todo');
  });
});

describe('job resume', () => {
  it('re-attaches to running jobs of the opened project', async () => {
    const pv = fixturePV();
    mockApi({
      [`GET /api/projects/${pv.project.id}/jobs`]: () => [
        { id: 'j1', kind: 'separate', project_id: pv.project.id, status: 'running', progress: 0.3, message: '', error: null, created: 'a', finished: null, output: null },
        { id: 'j2', kind: 'align', project_id: pv.project.id, status: 'succeeded', progress: 1, message: '', error: null, created: 'b', finished: 'c', output: null },
      ],
      [`GET /api/projects/${pv.project.id}`]: () => pv,
      'GET /api/jobs/': () => ({ id: 'j1', kind: 'separate', project_id: pv.project.id, status: 'running', progress: 0.4, message: '', error: null, created: 'a', finished: null, output: null }),
    });
    useApp.setState({ jobs: {} });
    const { openProject } = await import('./app');
    await openProject(pv.project.id);
    await tick(20);
    expect(Object.keys(useApp.getState().jobs)).toEqual(['j1']);
    expect(useApp.getState().jobs.j1.label).toBe('人声分离');
  });
});

describe('selecting several units', () => {
  beforeEach(() => seedStore('review'));

  it('Shift selects the units between in time order, ⌘ adds / removes one, a plain click selects one', async () => {
    const { selectUnit, selectedUnitIds } = await import('./app');
    const byTime = currentResult()!.units.filter((u) => u.start_ms !== null)
      .sort((a, b) => a.start_ms! - b.start_ms!).map((u) => u.unit_id);
    expect(byTime.length).toBeGreaterThanOrEqual(3);
    selectUnit(byTime[0]);
    selectUnit(byTime[2], 'range');
    expect(selectedUnitIds()).toEqual(byTime.slice(0, 3));
    expect(useApp.getState().selUnitId).toBe(byTime[0]);  // the anchor stays
    selectUnit(byTime[1], 'toggle');
    expect(selectedUnitIds()).toEqual([byTime[0], byTime[2]]);
    selectUnit(byTime[1]);
    expect(selectedUnitIds()).toEqual([byTime[1]]);
    // another unit selected elsewhere (arrow keys, the table): the group no longer counts
    selectUnit(byTime[0]);
    selectUnit(byTime[2], 'range');
    useApp.setState({ selUnitId: byTime[byTime.length - 1] });
    expect(selectedUnitIds()).toEqual([byTime[byTime.length - 1]]);
  });

  it('a moved group is one undo step for all its units', async () => {
    const { retimeUnits } = await import('./edits');
    const ids = currentResult()!.units.filter((u) => u.start_ms !== null).slice(0, 2).map((u) => u.unit_id);
    const api = mockApi({
      'POST /api/projects/': (c: any) => ({
        units: c.body.unit_ids.map((id: string) => {
          const u = structuredClone(currentResult()!.units.find((x) => x.unit_id === id)!);
          u.manual = { start_ms: u.start_ms! + 100, end_ms: u.end_ms! + 100, locked: true, at: '', note: '平移' };
          u.start_ms = u.manual.start_ms; u.end_ms = u.manual.end_ms;
          return u;
        }),
      }),
    });
    await retimeUnits(ids, 0, null);
    expect(api.find('POST', '/units/retime')[0].body).toEqual({ unit_ids: ids, start_ms: 0, end_ms: null });
    const undoStep = useApp.getState().undo.at(-1)!;
    expect(undoStep.label).toBe('平移 2 个单元');
    expect(undoStep.items!.map((i) => i.uid)).toEqual(ids);
  });
});
