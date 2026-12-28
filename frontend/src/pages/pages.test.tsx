// Every page renders against a real project fixture; key interactions send
// the expected API requests (mocked fetch).

import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { player } from '@/audio/player';
import { makeOverlays, StudioDock } from '@/components/shell/StudioDock';
import { Sidebar } from '@/components/shell/Sidebar';
import { currentResult, selectUnit, useApp, WAVE_HEIGHT } from '@/store/app';
import { undo } from '@/store/edits';
import { toKatakana } from '@/lib/format';
import { fixturePV, mockApi, renderUI, seedStore } from '@/test/helpers';
import { builtinSaved, plainStyle } from '@/test/style';
import { AlignPage } from './Align';
import { CalibratePage } from './Calibrate';
import { EnhancePage } from './Enhance';
import { ExportPage } from './Export';
import { HomePage } from './Home';
import { InputPage } from './Input';
import { ModePage } from './Mode';
import { ReviewPage } from './Review';
import { RerunsPanel } from './review/Alternatives';

const PID = 'proj';

/** Routes that behave like the server for the fixture project. */
function serverLike(pv = fixturePV()) {
  const viewResp = () => fixturePV();
  return mockApi({
    [`GET /api/projects/${PID}/results/`]: (c) => pv.project.results.find((r) => c.url.includes(r.id)),
    [`GET /api/projects/${PID}/export/`]: (c) => ({ filename: 'aligned-unit.lrc', media_type: 'text/plain', content: `[00:02.00]<00:02.00>君 ${c.url}`, warnings: ['增强 LRC 以片段为单位合并'] }),
    [`GET /api/projects/${PID}/audio/`]: () => ({ per_second: 200, mins: [0], maxs: [0], duration_ms: 16000, sample_rate: 44100 }),
    [`GET /api/projects/${PID}`]: viewResp,
    [`DELETE /api/projects/${PID}/lines/`]: (c) => {
      const v = fixturePV();
      v.project.lyrics.lines = v.project.lyrics.lines.filter((l) => !c.url.endsWith(`/lines/${l.id}`));
      return v;
    },
    'GET /api/projects': () => [{ id: PID, name: 'proj', mode: 'lrc', updated: pv.project.updated }],
    [`PUT /api/projects/${PID}/results/`]: (c) => {
      const r = currentResult()!;
      const u = structuredClone(r.units.find((x) => c.url.includes(x.unit_id))!);
      u.manual = { start_ms: c.body.start_ms, end_ms: c.body.end_ms, locked: true, at: '', note: '' };
      u.start_ms = c.body.start_ms;
      u.end_ms = c.body.end_ms;
      return u;
    },
    [`POST /api/projects/${PID}/results/`]: (c) => {  // .../lines/{lid}/retime: the whole line moved
      const r = currentResult()!;
      if (c.url.endsWith('/restore')) {
        const uid = decodeURIComponent(c.url.split('/units/')[1].split('/')[0]);
        return pv.project.results.find((x) => x.id === r.id)!.units.find((u) => u.unit_id === uid);
      }
      const lid = c.url.split('/lines/')[1].split('/')[0];
      const units = r.units.filter((x) => x.line_id === lid && x.start_ms !== null && x.end_ms !== null);
      const d = c.body.start_ms - Math.min(...units.map((x) => x.start_ms!));
      return { units: units.map((x) => ({ ...structuredClone(x), start_ms: x.start_ms! + d, end_ms: x.end_ms! + d,
        manual: { start_ms: x.start_ms! + d, end_ms: x.end_ms! + d, locked: true, at: '', note: '整行平移' } })) };
    },
    [`POST /api/projects/${PID}/align`]: () => ({ id: 'job1', kind: 'align', project_id: PID, status: 'queued', progress: 0, message: '', error: null, created: 'z', finished: null, output: null }),
    [`POST /api/projects/${PID}/lines/`]: (c) => c.url.endsWith('/reseparate')
      ? { id: 'line-sep-job', kind: 'line-reseparate', project_id: PID, status: 'queued', progress: 0, message: '', error: null, created: 'z', finished: null, output: null }
      : viewResp,
    [`POST /api/projects/${PID}/mix/preview-gain`]: () => ({ bus_gain: 1, peak_before: 0.5 }),
    [`POST /api/projects/${PID}/separation-ranges/preview`]: () => ({
      id: 'range-preview-job', kind: 'separation-range-preview', project_id: PID, status: 'queued',
      progress: 0, message: '', error: null, created: 'z', finished: null, output: null,
    }),
    [`POST /api/projects/${PID}/separation-ranges/apply`]: () => ({
      id: 'range-apply-job', kind: 'separation-range-apply', project_id: PID, status: 'queued',
      progress: 0, message: '', error: null, created: 'z', finished: null, output: null,
    }),
    [`POST /api/projects/${PID}/lyrics/parse`]: () => ({ preview_id: 'pv1', detected: 'lrc', warnings: ['示例警告'], error: null, doc: fixturePV().project.lyrics, extra_tracks: {} }),
    [`POST /api/projects/${PID}/ai/prompt`]: () => ({ prompt: 'PROMPT TEXT', snapshot_id: 'snap1', roundtrip_id: 'ai1' }),
    [`POST /api/projects/${PID}/ai/validate`]: () => ({ report_id: 'rep1', report: { ok: true, snapshot: 'snap1', roundtrip_id: 'ai1', warnings: [], errors: [], missing_line_ids: [], lines: [] } }),
    [`POST /api/projects/${PID}/calibration/`]: viewResp,
    [`POST /api/projects/${PID}/`]: viewResp,
    [`PATCH /api/projects/${PID}`]: viewResp,
    [`PUT /api/projects/${PID}/lines/`]: viewResp,
    'GET /api/diagnostics': () => ({ text: 'DIAGNOSTICS' }),
    'GET /api/jobs/range-preview-job': () => ({
      id: 'range-preview-job', kind: 'separation-range-preview', project_id: PID, status: 'succeeded',
      progress: 1, message: '完成', error: null, created: 'z', finished: 'z',
      output: { preview_id: 'p'.repeat(32), device: 'auto', base_sha256: {
        original: pv.project.audio.find((a) => a.role === 'original')!.sha256,
        vocals: pv.project.audio.find((a) => a.role === 'vocals')!.sha256,
        instrumental: pv.project.audio.find((a) => a.role === 'instrumental')!.sha256,
      }, entries: [
        { start_ms: 0, end_ms: 5000, source: 'original', preset: 'bs-roformer' },
      ] },
    }),
    'GET /api/jobs/range-apply-job': () => ({
      id: 'range-apply-job', kind: 'separation-range-apply', project_id: PID, status: 'succeeded',
      progress: 1, message: '完成', error: null, created: 'z', finished: 'z', output: { ranges_applied: 1 },
    }),
    'GET /api/jobs/': () => ({ id: 'job1', kind: 'align', project_id: PID, status: 'running', progress: 0.4, message: '解码', error: null, created: 'z', finished: null, output: null }),
  });
}

beforeEach(() => {
  player.reset();
});

describe('pages render without crashing', () => {
  const pages = [
    ['mode', ModePage, '选择对齐模式'],
    ['input', InputPage, '音频与歌词'],
    ['enhance', EnhancePage, '注音与人声分离'],
    ['calibrate', CalibratePage, '首音校准'],
    ['align', AlignPage, '对齐'],
    ['review', ReviewPage, '人工检查'],
    ['export', ExportPage, '导出'],
  ] as const;
  for (const [step, Page, title] of pages) {
    it(step, async () => {
      seedStore(step);
      serverLike();
      renderUI(<Page />);
      expect(await screen.findByRole('heading', { level: 1, name: title })).toBeInTheDocument();
    });
  }

  it('home (no project)', () => {
    useApp.setState({ pid: null, pv: null, projects: [] });
    serverLike();
    renderUI(<HomePage />);
    expect(screen.getByText('新建项目')).toBeInTheDocument();
  });

  it('plain-mode calibrate explains it is not needed', () => {
    const pv = fixturePV();
    pv.project.mode = 'plain';
    seedStore('calibrate', pv);
    serverLike();
    renderUI(<CalibratePage />);
    expect(screen.getAllByText(/普通模式/).length).toBeGreaterThan(0);
  });

  it('review without results shows an empty state', () => {
    const pv = fixturePV();
    pv.project.results = [];
    pv.project.active_result_id = null;
    pv.view.results = [];
    seedStore('review', pv);
    serverLike();
    renderUI(<ReviewPage />);
    expect(screen.getAllByRole('button', { name: /对齐/ }).length).toBeGreaterThan(0);
  });
});

describe('interactions', () => {
  it('review: editing a start time saves it (PUT) and is undoable', async () => {
    seedStore('review');
    const api = serverLike();
    renderUI(<ReviewPage />);
    const input = within(await screen.findByRole('table')).getAllByRole('spinbutton')[0] as HTMLInputElement;
    const orig = Number(input.value);
    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: String(orig - 15) } });
    fireEvent.blur(input);
    await waitFor(() => expect(api.find('PUT', '/units/')).toHaveLength(1));
    expect(api.find('PUT', '/units/')[0].body.start_ms).toBe(orig - 15);
    await waitFor(() => expect(useApp.getState().undo).toHaveLength(1));
  });

  it('review: without 平移, changing the line start edits only its boundary unit', async () => {
    seedStore('review');
    const api = serverLike();
    renderUI(<ReviewPage />);
    const start = await screen.findByRole('spinbutton', { name: '行首' }) as HTMLInputElement;
    const lineId = useApp.getState().selLineId!;
    const units = currentResult()!.units.filter((u) => u.line_id === lineId && u.start_ms !== null && u.end_ms !== null);
    const first = units.reduce((a, u) => u.start_ms! < a.start_ms! ? u : a);
    const orig = Number(start.value);
    expect(screen.getByRole('checkbox', { name: '平移' })).not.toBeChecked();
    fireEvent.focus(start);
    fireEvent.change(start, { target: { value: String(orig - 100) } });
    fireEvent.blur(start);
    await waitFor(() => expect(api.find('PUT', `/units/${first.unit_id}`)).toHaveLength(1));
    expect(api.find('PUT', `/units/${first.unit_id}`)[0].body).toMatchObject({
      start_ms: orig - 100, end_ms: first.end_ms,
    });
    expect(api.find('POST', '/retime')).toHaveLength(0);
    await waitFor(() => expect(useApp.getState().undo).toHaveLength(1));
    const step = useApp.getState().undo[0];
    expect(step.uid).toBe(first.unit_id);
  });

  it('review: 平移 makes the +/- buttons move both line boundaries', async () => {
    seedStore('review');
    const api = serverLike();
    renderUI(<ReviewPage />);
    const start = await screen.findByRole('spinbutton', { name: '行首' }) as HTMLInputElement;
    const end = screen.getByRole('spinbutton', { name: '行尾' }) as HTMLInputElement;
    const startMs = Number(start.value);
    const endMs = Number(end.value);
    fireEvent.click(screen.getByRole('checkbox', { name: '平移' }));
    fireEvent.click(screen.getByRole('button', { name: '行首 −100 ms' }));
    await waitFor(() => expect(api.find('POST', '/retime')).toHaveLength(1));
    expect(api.find('POST', '/retime')[0].body).toEqual({
      start_ms: startMs - 100, end_ms: endMs - 100,
    });
    expect(api.find('PUT', '/units/')).toHaveLength(0);
    await waitFor(() => expect(useApp.getState().undo[0]?.label).toBe('整行平移'));
  });

  it('review: the unchecked line-end nudge changes the end boundary, not the start', async () => {
    seedStore('review');
    const api = serverLike();
    renderUI(<ReviewPage />);
    const end = await screen.findByRole('spinbutton', { name: '行尾' }) as HTMLInputElement;
    const lineId = useApp.getState().selLineId!;
    const units = currentResult()!.units.filter((u) => u.line_id === lineId && u.start_ms !== null && u.end_ms !== null);
    const last = units.reduce((a, u) => u.end_ms! > a.end_ms! ? u : a);
    const nextEnd = Number(end.value) + 100;
    fireEvent.click(screen.getByRole('button', { name: '行尾 +100 ms' }));
    await waitFor(() => expect(api.find('PUT', `/units/${last.unit_id}`)).toHaveLength(1));
    expect(api.find('PUT', `/units/${last.unit_id}`)[0].body).toMatchObject({
      start_ms: last.start_ms, end_ms: nextEnd,
    });
    expect(api.find('POST', '/retime')).toHaveLength(0);
  });

  it('review: 一键对齐 saves the selected line starting at its current line head', async () => {
    seedStore('review');
    const api = serverLike();
    renderUI(<ReviewPage />);
    const lineId = useApp.getState().selLineId!;
    const units = currentResult()!.units.filter((u) => u.line_id === lineId && u.start_ms !== null);
    const startMs = Math.min(...units.map((u) => u.start_ms!));

    await userEvent.click(await screen.findByRole('button', { name: '一键对齐' }));
    await waitFor(() => expect(api.find('POST', '/align-sequence')).toHaveLength(1));
    expect(api.find('POST', '/align-sequence')[0].body).toEqual({ start_ms: startMs });
    await waitFor(() => expect(useApp.getState().undo.at(-1)?.label).toBe('一键对齐整行'));
  });

  it('review: taking the playhead anchors only the selected line boundary unit', async () => {
    seedStore('review');
    const api = serverLike();
    renderUI(<ReviewPage />);

    const start = await screen.findByRole('spinbutton', { name: '行首' }) as HTMLInputElement;
    const lineId = useApp.getState().selLineId!;
    const units = currentResult()!.units.filter((u) => u.line_id === lineId && u.start_ms !== null && u.end_ms !== null);
    const first = units.reduce((a, u) => u.start_ms! < a.start_ms! ? u : a);
    const last = units.reduce((a, u) => u.end_ms! > a.end_ms! ? u : a);
    const startTake = screen.getByRole('button', { name: '取播放头：行首' });
    const startMs = first.end_ms! + 25;
    player.offsetMs = startMs;
    expect(startTake).toBeDisabled();
    await userEvent.hover(start);
    expect(startTake).toBeEnabled();
    await userEvent.click(startTake);
    expect(start.value).toBe(String(startMs));
    await userEvent.tab();
    await waitFor(() => expect(api.find('PUT', `/units/${first.unit_id}`)).toHaveLength(1));
    expect(api.find('PUT', `/units/${first.unit_id}`)[0].body).toMatchObject({
      start_ms: startMs, end_ms: startMs + first.end_ms! - first.start_ms!,
    });

    const end = screen.getByRole('spinbutton', { name: '行尾' }) as HTMLInputElement;
    const endTake = screen.getByRole('button', { name: '取播放头：行尾' });
    const endMs = last.end_ms! + 1;
    player.offsetMs = endMs;
    await userEvent.hover(end);
    await userEvent.click(endTake);
    expect(end.value).toBe(String(endMs));
    await userEvent.tab();
    await waitFor(() => expect(api.find('PUT', `/units/${last.unit_id}`)).toHaveLength(1));
    expect(api.find('PUT', `/units/${last.unit_id}`)[0].body).toMatchObject({
      start_ms: last.start_ms, end_ms: endMs,
    });
    expect(api.find('POST', '/retime')).toHaveLength(0);
  });

  it('review: overlapping voices share a clock but moving and selecting never touches the other voice', async () => {
    const pv = fixturePV();
    const [first, second, third] = pv.project.lyrics.lines;
    second.voice = '和声';
    for (const r of pv.project.results) {
      for (const t of [...r.lines, ...r.units]) {
        if (t.line_id !== second.id) continue;
        if (t.start_ms !== null) t.start_ms -= 3200;
        if (t.end_ms !== null) t.end_ms -= 3200;
      }
    }
    seedStore('review', pv);
    const api = serverLike(structuredClone(pv));
    renderUI(<ReviewPage />);
    const units = (lid: string) => currentResult()!.units.filter((u) => u.line_id === lid && u.start_ms !== null);
    const before = structuredClone(units(first.id));
    const get = makeOverlays();
    await userEvent.click(await screen.findByRole('button', { name: /和声 · 第 2 行/ }));
    expect(get().units.map((u) => u.id)).toEqual(currentResult()!.units.filter((u) => u.line_id === second.id).map((u) => u.unit_id));
    await userEvent.click(screen.getByRole('button', { name: '后移 50 毫秒' }));
    await waitFor(() => expect(useApp.getState().undo.at(-1)?.label).toBe('整行平移'));
    expect(api.find('POST', '/lines/L0002/retime')[0].body).toEqual({ start_ms: 2330, end_ms: null });
    expect(units(first.id)).toEqual(before);
    expect(units(second.id)[0].start_ms).toBe(2330);
    await act(async () => { await undo(); });
    expect(units(second.id)[0].start_ms).toBe(2280);
    expect(units(first.id)).toEqual(before);
    const block = screen.getByRole('button', { name: /和声 · 第 2 行/ });
    vi.spyOn(block.parentElement!, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 600, 40));
    block.setPointerCapture = vi.fn();
    fireEvent.pointerDown(block, { button: 0, pointerId: 1, clientX: 125 });
    fireEvent.pointerMove(block, { pointerId: 1, clientX: 135 });
    fireEvent.pointerUp(block, { pointerId: 1, clientX: 135 });
    await waitFor(() => expect(units(second.id)[0].start_ms).toBe(2480));
    expect(units(first.id)).toEqual(before);
    act(() => {
      selectUnit(before[0].unit_id);
      selectUnit(units(third.id)[0].unit_id, 'range');
    });
    expect(useApp.getState().selUnitIds).not.toContain(units(second.id)[0].unit_id);
  });

  it('review: end before start is rejected locally', async () => {
    seedStore('review');
    const api = serverLike();
    renderUI(<ReviewPage />);
    const inputs = within(await screen.findByRole('table')).getAllByRole('spinbutton');
    fireEvent.change(inputs[1], { target: { value: '1' } });
    fireEvent.blur(inputs[1]);
    await new Promise((r) => setTimeout(r, 20));
    expect(api.find('PUT', '/units/')).toHaveLength(0);
    expect(useApp.getState().toasts.at(-1)?.kind).toBe('error');
  });

  it('calibrate: M before audio is loaded asks to load audio', async () => {
    seedStore('calibrate');
    const api = serverLike();
    renderUI(<CalibratePage />);
    await screen.findByRole('heading', { level: 1, name: '首音校准' });
    fireEvent.keyDown(document.body, { key: 'm', code: 'KeyM' });
    expect(api.find('POST', '/calibration/mark')).toHaveLength(0);
    expect(useApp.getState().toasts.at(-1)?.title).toMatch(/音频/);
  });

  it('calibrate: M marks the playhead position', async () => {
    seedStore('calibrate');
    const api = serverLike();
    renderUI(<CalibratePage />);
    await screen.findByRole('heading', { level: 1, name: '首音校准' });
    player.durationMs = 16000; // audio loaded
    player.offsetMs = 2097;
    fireEvent.keyDown(document.body, { key: 'm', code: 'KeyM' });
    await waitFor(() => expect(api.find('POST', '/calibration/mark')).toHaveLength(1));
    expect(api.find('POST', '/calibration/mark')[0].body).toMatchObject({ marked_ms: 2097 });
  });

  it('align: offline MMS_FA needs weights even when its libraries are installed', async () => {
    const pv = fixturePV();
    Object.assign(pv.project.config, { backend: 'mms-fa', model_id: null, model_revision: null, backend_auto: false });
    seedStore('align', pv);
    const info = useApp.getState().info!;
    const missing = { name: 'mms-fa', available: false, weights_ready: false, offline: true, missing: [],
      description: 'MMS_FA', default_model: 'mms-fa', license: 'cc-by-nc-4.0', languages: ['zh'] };
    useApp.setState({ info: { ...info, backends: [missing] } });
    serverLike(pv);
    renderUI(<AlignPage />);
    expect(screen.getByRole('option', { name: /缺少离线权重/ })).toBeDisabled();
    expect(screen.getByText(/mms_fa_uint8.onnx/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '开始对齐' })).toBeDisabled();
    act(() => useApp.setState({ info: { ...info, backends: [{ ...missing, available: true, weights_ready: true }] } }));
    expect(screen.getByRole('button', { name: '开始对齐' })).toBeEnabled();
  });

  it('align: start sends a job request and tracks it', async () => {
    seedStore('align');
    const api = serverLike();
    renderUI(<AlignPage />);
    await userEvent.click(await screen.findByRole('button', { name: /开始对齐/ }));
    await waitFor(() => expect(api.find('POST', '/align')).toHaveLength(1));
    await waitFor(() => expect(Object.keys(useApp.getState().jobs)).toContain('job1'));
  });

  it('review: bounded rerun sends the displayed line boundaries and force ID', async () => {
    seedStore('review');
    const api = serverLike();
    renderUI(<ReviewPage />);
    const lineId = useApp.getState().selLineId!;
    const units = currentResult()!.units.filter((u) => u.line_id === lineId && u.start_ms !== null && u.end_ms !== null);
    const start = Math.min(...units.map((u) => u.start_ms!));
    const end = Math.max(...units.map((u) => u.end_ms!));

    await userEvent.click(await screen.findByRole('button', { name: '按边界重排' }));
    await waitFor(() => expect(api.find('POST', '/align')).toHaveLength(1));
    expect(api.find('POST', '/align')[0].body).toEqual({
      line_ids: [lineId],
      parent_result_id: currentResult()!.id,
      force_line_ids: [lineId],
      line_bounds: { [lineId]: [start, end] },
    });
  });

  it('review: 对比 merges candidates and local reruns into one tab', async () => {
    seedStore('review');
    serverLike();
    renderUI(<ReviewPage />);
    const tabs = await screen.findAllByRole('tab');
    expect(tabs).toHaveLength(4);
    expect(screen.getByRole('tab', { name: /对比/ })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: /二次分离/ })).toBeInTheDocument();
    expect(screen.queryByRole('tab', { name: /^候选/ })).toBeNull();
  });

  it('review: shows live progress while an align job runs', async () => {
    seedStore('review');
    serverLike();
    const running = { id: 'jrun', kind: 'align', project_id: 'proj', status: 'running', progress: 0.42, message: '正在对齐：解码 42%',
      error: null, created: '2026-01-01T00:00:00+00:00', finished: null, output: null, label: '按边界重排' };
    useApp.setState((st) => ({
      jobs: { ...st.jobs, jrun: running as any },
      jobHistory: { ...st.jobHistory, jrun: running as any },
    }));
    renderUI(<ReviewPage />);
    expect(await screen.findByText(/正在对齐：解码 42%/)).toBeInTheDocument();
    expect(screen.getByRole('progressbar', { name: '对齐进度' })).toBeInTheDocument();
  });

  it('review: 二次分离人声 runs on the selected line\'s own audio', async () => {    seedStore('review');
    const api = serverLike();
    renderUI(<ReviewPage />);
    await userEvent.click(await screen.findByRole('button', { name: '二次分离人声' }));
    await userEvent.click(await screen.findByRole('button', { name: /开始二次分离/ }));
    await waitFor(() => expect(api.find('POST', '/lines/reseparate')).toHaveLength(1));
    const call = api.find('POST', '/lines/reseparate')[0];
    expect(call.body).toMatchObject({ source: 'instrumental', device: 'auto' });
    expect((call.body as any).line_ids).toHaveLength(1);
  });

  it.each([true, false])('review: displays, plays and submits the only timed selection (skip untimed %s)', async (skip) => {
    const pv = fixturePV();
    const r = pv.project.results.find((x) => x.id === pv.project.active_result_id)!;
    const second = r.lines[1];
    if (skip) r.lines[0].start_ms = r.lines[0].end_ms = null;
    seedStore('review', pv);
    const api = serverLike(pv);
    const play = vi.spyOn(player, 'playRange').mockImplementation(() => {});
    renderUI(<ReviewPage />);
    const boxes = await screen.findAllByRole('checkbox', { name: /用于局部重跑或二次分离/ });
    if (skip) await userEvent.click(boxes[0]);
    await userEvent.click(boxes[1]);
    await userEvent.click(await screen.findByRole('tab', { name: /二次分离/ }));
    expect(await screen.findByText('第 2 行')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: '循环试听整行' }));
    expect(play).toHaveBeenCalledWith(second.start_ms, second.end_ms, expect.objectContaining({ loop: true }));
    play.mockRestore();
    await userEvent.click(screen.getByRole('button', { name: /开始二次分离/ }));
    await waitFor(() => expect(api.find('POST', '/lines/reseparate')).toHaveLength(1));
    expect(api.find('POST', '/lines/reseparate')[0].body).toMatchObject({
      result_id: r.id, line_ids: [second.line_id], expected_spans: { [second.line_id]: [second.start_ms, second.end_ms] },
    });
  });

  it('review: 二次分离 runs on every checked line in one job', async () => {
    seedStore('review');
    const api = serverLike();
    renderUI(<ReviewPage />);
    const boxes = await screen.findAllByRole('checkbox', { name: /用于局部重跑或二次分离/ });
    await userEvent.click(boxes[0]);
    await userEvent.click(boxes[1]);
    await userEvent.click(await screen.findByRole('tab', { name: /二次分离/ }));
    await userEvent.click(await screen.findByRole('button', { name: /二次分离所选 2 行/ }));
    await waitFor(() => expect(api.find('POST', '/lines/reseparate')).toHaveLength(1));
    const body = api.find('POST', '/lines/reseparate')[0].body;
    expect(body.line_ids).toHaveLength(2);
    expect(new Set(body.line_ids).size).toBe(2);
  });

  it.each([true, false])('review: a bounded rerun can replace locked units only when complete (%s)', async (complete) => {
    const pv = fixturePV();
    const parent = pv.project.results.find((r) => r.id === pv.project.active_result_id)!;
    const lineId = parent.lines[0].line_id;
    const rerun = structuredClone(parent);
    rerun.id = 'bounded-rerun';
    rerun.parent_result_id = parent.id;
    rerun.coverage = { ...rerun.coverage, full: false, line_ids: [lineId] };
    rerun.lines = rerun.lines.filter((line) => line.line_id === lineId);
    rerun.units = rerun.units.filter((unit) => unit.line_id === lineId);
    if (!complete) rerun.units.at(-1)!.status = 'failed';
    rerun.stats = { ...rerun.stats, force_realign_line_ids: [lineId] };
    pv.project.results.push(rerun);
    const summary = pv.view.results.find((r) => r.id === parent.id)!;
    pv.view.results.push({ ...summary, id: rerun.id, parent_result_id: parent.id, coverage: rerun.coverage });

    seedStore('review', pv);
    const api = mockApi({
      [`POST /api/projects/${PID}/results/${parent.id}/adopt`]: () => ({}),
      [`GET /api/projects/${PID}`]: () => pv,
    });
    renderUI(<RerunsPanel result={parent} lineId={lineId} />);
    const adopt = await screen.findByRole('button', { name: '采用并替换人工时间' });
    if (!complete) {
      expect(adopt).toBeDisabled();
      return;
    }
    await userEvent.click(adopt);
    await waitFor(() => expect(api.find('POST', `/results/${parent.id}/adopt`)).toHaveLength(1));
    expect(api.find('POST', `/results/${parent.id}/adopt`)[0].body).toMatchObject({
      from_result_id: rerun.id,
      line_ids: [lineId],
      override_locked: true,
    });
  });

  it('waits for mix gain, reports failed requests and applies the retried gain before playback', async () => {
    player.setSource('original');
    const pv = fixturePV();
    pv.view.audio.instrumental!.keep_vocal_hash = 'kept';
    seedStore('export', pv);
    let attempts = 0;
    mockApi({
      'GET /api/projects/proj/audio/': () => new Response(new ArrayBuffer(8)),
      'GET /api/': () => [],
      'POST /api/projects/proj/mix/preview-gain': () => ++attempts === 1
        ? new Response('{}', { status: 500 }) : { bus_gain: 0.82, peak_before: 1.178 },
    });
    await player.syncAssets(PID, pv);
    renderUI(<ExportPage />);
    const preview = screen.getByRole('button', { name: '试听此混音' });
    expect(preview).toBeDisabled();
    fireEvent.click(preview);
    expect(player.source).toBe('original');
    const retry = await screen.findByRole('button', { name: '重新计算' });
    expect(preview).toBeDisabled();
    fireEvent.click(retry);
    await waitFor(() => expect(preview).toBeEnabled());
    fireEvent.click(preview);
    await waitFor(() => expect(player.playing).toBe(true));
    expect(player.mix.bus).toBe(0.82);
    expect(player.source).toBe('mix');
  });

  it('export: preview opens a dialog with the content and loss warnings', async () => {
    seedStore('export');
    serverLike();
    renderUI(<ExportPage />);
    const buttons = await screen.findAllByRole('button', { name: /预览/ });
    await userEvent.click(buttons[0]);
    const dialog = await screen.findByRole('dialog');
    expect(await within(dialog).findByText(/\[00:02.00\]/)).toBeInTheDocument();
  });

  it('input: paste → parse → preview → apply', async () => {
    seedStore('input');
    const api = serverLike();
    renderUI(<InputPage />);
    const ta = await screen.findByPlaceholderText(/每行一句歌词/);
    fireEvent.change(ta, { target: { value: '[00:01.00]きみと' } });
    await userEvent.click(screen.getByRole('button', { name: /解析预览/ }));
    await waitFor(() => expect(api.find('POST', '/lyrics/parse')).toHaveLength(1));
    expect(api.find('POST', '/lyrics/parse')[0].body).toMatchObject({ text: '[00:01.00]きみと', origin: 'paste' });
    await userEvent.click(await screen.findByRole('button', { name: /应用到项目/ }));
    await waitFor(() => expect(api.find('POST', '/lyrics/apply')[0]?.body).toEqual({ preview_id: 'pv1' }));
  });

  it('input: assign only selected lines to an independent voice', async () => {
    seedStore('input');
    const api = serverLike();
    renderUI(<InputPage />);
    await userEvent.click(await screen.findByRole('checkbox', { name: '选择第 1 行' }));
    await userEvent.click(screen.getByRole('button', { name: /应用到所选演唱行/ }));
    await waitFor(() => expect(api.find('POST', '/lines/voice')[0]?.body).toEqual({
      line_ids: [fixturePV().project.lyrics.lines[0].id], voice: '和声',
    }));
  });

  it('input: selected lines can be marked 不参与分离', async () => {
    seedStore('input');
    const api = serverLike();
    const pv = fixturePV();
    renderUI(<InputPage />);
    await userEvent.click(await screen.findByRole('checkbox', { name: '选择第 1 行' }));
    await userEvent.click(screen.getByRole('button', { name: /不参与分离/ }));
    await waitFor(() => expect(api.find('POST', '/lines/keep-vocal')).toHaveLength(1));
    expect(api.find('POST', '/lines/keep-vocal')[0].body).toEqual({
      line_ids: [pv.project.lyrics.lines[0].id], keep: true,
    });
  });

  it('input and enhance: a line can be deleted (after a second click)', async () => {
    localStorage.removeItem('kara.enhanceTab');
    for (const [step, Page] of [['input', InputPage], ['enhance', EnhancePage]] as const) {
      seedStore(step);
      const api = serverLike();
      const pv = fixturePV();
      const { unmount } = renderUI(<Page />);
      await userEvent.click(await screen.findByRole('button', { name: '删除第 1 行' }));
      expect(api.find('DELETE', '/lines/')).toHaveLength(0);
      await userEvent.click(screen.getByRole('button', { name: '删除' }));
      await waitFor(() => expect(api.find('DELETE', '/lines/')).toHaveLength(1));
      expect(api.find('DELETE', '/lines/')[0].url).toContain(`/lines/${pv.project.lyrics.lines[0].id}`);
      await waitFor(() => expect(useApp.getState().pv!.project.lyrics.lines).toHaveLength(pv.project.lyrics.lines.length - 1));
      unmount();
    }
  });

  it('enhance: prompt → validate', async () => {
    seedStore('enhance');
    const api = serverLike();
    Object.assign(navigator, { clipboard: { writeText: vi.fn(async () => {}) } });
    renderUI(<EnhancePage />);
    await userEvent.click(await screen.findByRole('tab', { name: /AI 注音/ }));
    await userEvent.click(await screen.findByRole('button', { name: /复制 AI 提示词/ }));
    await waitFor(() => expect(api.find('POST', '/ai/prompt')).toHaveLength(1));
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith('PROMPT TEXT');
    const reply = screen.getByPlaceholderText(/网页聊天的回复/);
    fireEvent.change(reply, { target: { value: '{"format":"kara-align/reading-patch"}' } });
    await userEvent.click(screen.getByRole('button', { name: /^校验$/ }));
    await waitFor(() => expect(api.find('POST', '/ai/validate')).toHaveLength(1));
  });

  it('enhance: a word without a reading (digits) can be given one; punctuation stays text', async () => {
    localStorage.removeItem('kara.enhanceTab');
    const pv = fixturePV();
    const line = pv.project.lyrics.lines[0];
    const seg = (surface: string) => ({ ...line.segments[0], id: `s-${surface}`, surface, reading: null, units: [],
      reading_source: 'none' as const, uncertain: surface === '3', confirmed: false, candidates: [] });
    line.text = `3、${line.text}`;
    line.segments = [seg('3'), seg('、'), ...line.segments];
    seedStore('enhance', pv);
    serverLike();
    renderUI(<EnhancePage />);
    const digit = await screen.findByRole('button', { name: /^3\s*没有读音/ });
    expect(screen.queryByRole('button', { name: /^、/ })).toBeNull();
    await userEvent.click(digit);
    expect(await screen.findByRole('dialog', { name: /修改读音：3/ })).toBeInTheDocument();
  });

  it('enhance: a word can always or never show its ruby', async () => {
    localStorage.removeItem('kara.enhanceTab');
    seedStore('enhance');
    const api = serverLike();
    renderUI(<EnhancePage />);
    const [chip] = await screen.findAllByRole('button', { name: /^君/ });
    await userEvent.click(chip);
    const dialog = await screen.findByRole('dialog', { name: /修改读音：君/ });
    expect(within(dialog).getByRole('radio', { name: '自动' })).toBeChecked();
    await userEvent.click(within(dialog).getByRole('radio', { name: '不显示' }));
    await userEvent.click(within(dialog).getByRole('button', { name: '保存' }));
    await waitFor(() => expect(api.find('PUT', '/segments/')[0]?.body).toMatchObject({ ruby: 'hide' }));
  });

  it('enhance: editing the reading clears the units field', async () => {
    localStorage.removeItem('kara.enhanceTab');
    seedStore('enhance');
    serverLike();
    renderUI(<EnhancePage />);
    const [chip] = await screen.findAllByRole('button', { name: /^君/ });
    await userEvent.click(chip);
    const dialog = await screen.findByRole('dialog', { name: /修改读音：君/ });
    const units = within(dialog).getByRole('textbox', { name: /发音单元/ });
    expect((units as HTMLInputElement).value).not.toBe('');
    await userEvent.type(within(dialog).getByRole('textbox', { name: /^读音/ }), 'くん');
    expect(units).toHaveValue('');
  });

  it('accepts mixed kana units but rejects a spelling mismatch', async () => {
    localStorage.removeItem('kara.enhanceTab');
    seedStore('enhance');
    const api = serverLike();
    renderUI(<EnhancePage />);
    await userEvent.click((await screen.findAllByRole('button', { name: /^君/ }))[0]);
    const editor = within(await screen.findByRole('dialog', { name: /修改读音：君/ }));
    const save = editor.getByRole('button', { name: '保存' });
    const units = editor.getByRole('textbox', { name: /发音单元/ });
    fireEvent.change(editor.getByRole('textbox', { name: /^读音/ }), { target: { value: 'メッセージ' } });
    fireEvent.change(units, { target: { value: 'め / せ / ー / じ' } });
    expect(save).toBeDisabled();
    fireEvent.change(units, { target: { value: 'め / っ / せ / ー / じ' } });
    await userEvent.click(save);
    await waitFor(() => expect(api.find('PUT', '/segments/').at(-1)?.body).toMatchObject({
      reading: 'メッセージ', units: ['め', 'っ', 'せ', 'ー', 'じ'], apply_same: false,
    }));
  });

  it('lets a symbol receive its own singing time or remain silent', async () => {
    localStorage.removeItem('kara.enhanceTab');
    const pv = fixturePV();
    const line = pv.project.lyrics.lines.find(l => l.segments.some(s => s.surface === '君'))!;
    line.text = '%';
    line.segments = [{ ...line.segments[0], surface: '%', reading: null, reading_source: 'none', units: [] }];
    seedStore('enhance', pv);
    const api = serverLike();
    renderUI(<EnhancePage />);
    await userEvent.click(await screen.findByRole('button', { name: /^%/ }));
    const editor = within(await screen.findByRole('dialog', { name: /修改读音：%/ }));
    fireEvent.change(editor.getByRole('textbox', { name: /^读音/ }), { target: { value: 'パーセント' } });
    expect(editor.getByRole('button', { name: '保存' })).toBeEnabled();
    const mute = editor.getByRole('switch', { name: '仅显示原文，不参与演唱' });
    await userEvent.click(mute);
    await userEvent.click(editor.getByRole('button', { name: '保存' }));
    expect(api.find('PUT', '/segments/')[0].body).toMatchObject({ reading: '', units: null, apply_same: false });
  });

  it('splits a kanji word, validates both readings and submits them together', async () => {
    localStorage.removeItem('kara.enhanceTab');
    const pv = fixturePV();
    const line = pv.project.lyrics.lines.find(l => l.segments.some(s => s.surface === '君'))!;
    line.text = '今日';
    line.segments = [{ ...line.segments[0], surface: '今日', reading: 'きょう', units: [] }];
    seedStore('enhance', pv);
    const api = serverLike();
    renderUI(<EnhancePage />);
    await userEvent.click((await screen.findAllByRole('button', { name: '拆分 / 合并' }))[0]);
    const editor = within(await screen.findByRole('dialog', { name: /逐字读音/ }));
    await userEvent.click(editor.getByRole('button', { name: '汉字逐字拆分' }));
    const save = editor.getByRole('button', { name: '保存整行' });
    expect(save).toBeDisabled();
    fireEvent.change(editor.getByLabelText('「今」的读音'), { target: { value: 'きょ' } });
    fireEvent.change(editor.getByLabelText('「日」的读音'), { target: { value: 'う' } });
    await userEvent.click(save);
    expect(api.find('PUT', '/words')[0].body.words.map((w: any) => w.reading)).toEqual(['きょ', 'う']);
  });

  it('enhance: a reading can be applied to every same word at once', async () => {
    localStorage.removeItem('kara.enhanceTab');
    const pv = fixturePV();
    const other = pv.project.lyrics.lines.find((l) => l.id === 'L0004')!.segments.find((s) => s.surface === '君')!;
    other.confirmed = false;
    other.reading_source = 'rule';
    seedStore('enhance', pv);
    const api = serverLike();
    renderUI(<EnhancePage />);
    const [chip] = await screen.findAllByRole('button', { name: /^君/ });
    await userEvent.click(chip);
    const dialog = await screen.findByRole('dialog', { name: /修改读音：君/ });
    const same = within(dialog).getByRole('switch', { name: /相同的词一起改（还有 1 处「君」）/ });
    expect(same).not.toBeChecked();
    fireEvent.change(within(dialog).getByRole('textbox', { name: /^读音/ }), { target: { value: 'くん' } });
    await userEvent.click(same);
    expect(within(dialog).getByText(/将更新以下 1 处/)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole('button', { name: '保存' }));
    await waitFor(() => expect(api.find('PUT', '/segments/').at(-1)?.body).toMatchObject({ apply_same: true }));
  });

  it('enhance: a reading the lyrics write in katakana, and brackets taken for a reading', async () => {
    localStorage.removeItem('kara.enhanceTab');
    const pv = fixturePV();
    const line = pv.project.lyrics.lines[0];
    const word = line.segments.find((s) => s.units.length > 1)!;
    word.katakana = true;
    const brackets = { ...word, id: 's-br', surface: '(ライバル)', reading: null, units: [], katakana: false, hidden: true };
    line.segments.splice(line.segments.indexOf(word) + 1, 0, brackets);
    line.text = line.segments.map((s) => s.surface).join('');
    seedStore('enhance', pv);
    const api = serverLike();
    renderUI(<EnhancePage />);
    const [chip] = await screen.findAllByRole('button', { name: new RegExp(`^${word.surface}`) });  // (line 1 first)
    expect(chip).toHaveTextContent(toKatakana(word.units[0].reading));
    await userEvent.click(screen.getByRole('button', { name: '(ライバル)' }));
    await userEvent.click(await screen.findByRole('button', { name: '显示' }));
    await waitFor(() => expect(api.find('PUT', '/segments/s-br/hidden')[0]?.body).toEqual({ hidden: false }));
  });

  it('enhance: a failed separation offers its diagnostics to copy', async () => {
    localStorage.setItem('kara.enhanceTab', 'separation');
    seedStore('enhance');
    const api = serverLike();
    const pid = useApp.getState().pid!;
    const failed = { id: 'jsep', kind: 'separate', project_id: pid, status: 'failed', progress: 0.4, message: '',
      error: '人声分离超过 37 分钟没有完成，已停止', created: 'z', finished: 'z', output: null } as const;
    useApp.setState((st) => ({ jobHistory: { ...st.jobHistory, jsep: failed as any } }));
    const writeText = vi.fn(async () => {});
    Object.assign(navigator, { clipboard: { writeText } });
    renderUI(<EnhancePage />);
    expect(await screen.findByText(/失败原因：人声分离超过 37 分钟/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /复制诊断信息/ }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('DIAGNOSTICS'));
    expect(api.find('GET', '/api/diagnostics')[0].url).toContain('job=jsep');
  });

  it('enhance: the three tasks are tabs with their status, and a draft survives switching', async () => {
    localStorage.removeItem('kara.enhanceTab');
    seedStore('enhance');
    serverLike();
    renderUI(<EnhancePage />);
    const tabs = await screen.findAllByRole('tab');
    expect(tabs.map((t) => t.getAttribute('aria-selected'))).toEqual(['true', 'false', 'false']);
    // separation is reachable without scrolling past the readings, and shows its state
    const sep = screen.getByRole('tab', { name: /人声分离/ });
    expect(sep).toHaveTextContent(/已有 人声 \+ 伴奏/);
    expect(screen.queryByRole('button', { name: /开始分离/ })).toBeNull();
    await userEvent.click(sep);
    expect(screen.getByRole('button', { name: /开始分离/ })).toBeInTheDocument();
    expect(localStorage.getItem('kara.enhanceTab')).toBe('separation');
    // a pasted AI reply is still there after looking at the readings
    await userEvent.click(screen.getByRole('tab', { name: /AI 注音/ }));
    fireEvent.change(screen.getByPlaceholderText(/网页聊天的回复/), { target: { value: 'draft' } });
    await userEvent.click(screen.getByRole('tab', { name: /读音与发音单元/ }));
    await userEvent.click(screen.getByRole('tab', { name: /AI 注音/ }));
    expect(screen.getByPlaceholderText(/网页聊天的回复/)).toHaveValue('draft');
  });

  it('mode: switching sends PATCH', async () => {
    seedStore('mode');
    const api = serverLike();
    renderUI(<ModePage />);
    await userEvent.click(screen.getByRole('radio', { name: /普通模式/ }));
    await waitFor(() => expect(api.find('PATCH', `/projects/${PID}`)[0].body).toEqual({ mode: 'plain' }));
  });

  it('sidebar navigates between steps', async () => {
    seedStore('mode');
    serverLike();
    renderUI(<Sidebar />);
    await userEvent.click(screen.getByRole('button', { name: /导出/ }));
    expect(useApp.getState().step).toBe('export');
  });
});

describe('studio dock', () => {
  it('shows the time jump position in milliseconds, including while editing', async () => {
    seedStore('review');
    serverLike();
    renderUI(<StudioDock />);
    await waitFor(() => expect(player.availableSources()).toContain('original'));
    act(() => player.seek(12345.6));
    expect(await screen.findByText('12346 ms')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: '当前时间（点击输入跳转）' }));
    const input = screen.getByRole('textbox', { name: '跳转到时间' });
    await userEvent.clear(input);
    await userEvent.type(input, '0:08.125');
    expect(screen.getByText('8125 ms')).toBeInTheDocument();
  });

  it('renders the long mix sliders and a draggable divider', async () => {
    seedStore('review');
    serverLike();
    renderUI(<StudioDock />);
    const sep = await screen.findByRole('separator', { name: /波形高度/ });
    const h0 = useApp.getState().waveHeight;
    // keyboard resizing (the handle sits above the dock: ArrowUp grows it)
    act(() => { fireEvent.keyDown(sep, { key: 'ArrowUp' }); });
    expect(useApp.getState().waveHeight).toBe(Math.min(WAVE_HEIGHT.max, h0 + 10));
    act(() => { fireEvent.doubleClick(sep); });
    expect(useApp.getState().waveHeight).toBe(WAVE_HEIGHT.default);
    // pointer dragging
    act(() => { fireEvent.pointerDown(sep, { clientY: 500 }); });
    act(() => { window.dispatchEvent(new MouseEvent('pointermove', { clientY: 440 }) as any); });
    act(() => { window.dispatchEvent(new MouseEvent('pointerup') as any); });
    expect(useApp.getState().waveHeight).toBe(WAVE_HEIGHT.default + 60);
  });
});

describe('video in / reduced-vocal video out', () => {
  const withVideo = () => {
    const pv = fixturePV();
    const orig = pv.project.audio.find((a) => a.role === 'original')!;
    pv.project.video = {
      id: 'v1', sha256: 'abc', path: 'assets/abc.mp4', filename: 'clip.mp4', container: '.mp4', duration_ms: 16000,
      width: 1920, height: 1080, fps: 29.97, video_codec: 'h264', audio_codec: 'aac', audio_offset_s: 0, audio_sha256: orig.sha256,
    };
    return pv;
  };

  it('the original upload accepts video files', async () => {
    seedStore('input');
    serverLike();
    const { container } = renderUI(<InputPage />);
    const inputs = [...container.querySelectorAll('input[type=file]')] as HTMLInputElement[];
    expect(inputs.some((i) => i.accept.includes('.mp4') && i.accept.includes('video/*'))).toBe(true);
  });

  it('shows where the original audio came from', () => {
    seedStore('input', withVideo());
    serverLike();
    renderUI(<InputPage />);
    expect(screen.getByText(/来自视频 clip.mp4/)).toBeInTheDocument();
  });

  it('export offers the video button only with a video, and posts the mix settings', async () => {
    seedStore('export');
    serverLike();
    const first = renderUI(<ExportPage />);
    expect(screen.queryByRole('button', { name: /导出降低人声的视频/ })).toBeNull();
    first.unmount();

    const pv = withVideo();
    pv.view.audio.vocals = { asset_id: 'x', available: true, duration_ms: 16000, sample_rate: 44100 };
    pv.view.audio.instrumental = { asset_id: 'y', available: true, duration_ms: 16000, sample_rate: 44100 };
    seedStore('export', pv);
    const api = serverLike();
    renderUI(<ExportPage />);
    const btn = await screen.findByRole('button', { name: /导出降低人声的视频/ });
    await userEvent.click(btn);
    await waitFor(() => expect(api.find('POST', '/video/export')).toHaveLength(1));
    expect(api.find('POST', '/video/export')[0].body).toMatchObject({ vocal_keep_pct: pv.project.mix.vocal_keep_pct });
  });

  it('the dock keeps only a volume control (no vocal / instrumental sliders)', () => {
    seedStore('review');
    serverLike();
    renderUI(<StudioDock />);
    expect(screen.queryByRole('textbox', { name: /人声保留/ })).toBeNull();
    expect(screen.queryByRole('textbox', { name: /伴奏/ })).toBeNull();
    expect(screen.getByRole('textbox', { name: /音量/ })).toBeInTheDocument();
  });
});

describe('dock track switching', () => {
  it('offers only original / vocals / instrumental (no custom mix)', () => {
    seedStore('review');
    serverLike();
    renderUI(<StudioDock />);
    expect(screen.queryByRole('radio', { name: '自定义混音' })).toBeNull();
  });

  it('the waveform loads the peaks of the selected track', async () => {
    const pv = seedStore('review');
    const api = serverLike();
    renderUI(<StudioDock />);
    const orig = pv.project.audio.find((a) => a.role === 'original')!;
    const voc = pv.project.audio.find((a) => a.role === 'vocals')!;
    await waitFor(() => expect(api.find('GET', `/audio/${orig.id}/peaks`).length).toBeGreaterThan(0));
    act(() => player.setSource('vocals'));
    await waitFor(() => expect(api.find('GET', `/audio/${voc.id}/peaks`).length).toBeGreaterThan(0));
    act(() => player.setSource('original'));
  });
});

describe('karaoke subtitles page', () => {
  const DEFAULT_STYLE = plainStyle();

  let info: { fields: Record<string, string>; labels: Record<string, string>; text: string | null };

  function karaokeServer() {
    info = {
      fields: { title: 'わたぐも', artist: '黒沢ともよ', album: 'STARLIGHT MASTER 13' },
      labels: { title: '歌名', artist: '歌手', album: '专辑', lyricist: '作词', composer: '作曲', arranger: '编曲' }, text: null,
    };
    const api = serverLike();
    const base = api.fn.getMockImplementation()!;
    api.fn.mockImplementation(async (url: string, init?: RequestInit) => {
      const u = String(url);
      const json = (x: unknown) => new Response(JSON.stringify(x), { status: 200 });
      if (u === '/api/fonts') return json({ default: 'Hiragino Sans', families: [{ family: 'Hiragino Sans', names: ['Hiragino Sans'], bold: true }] });
      if (u === '/api/karaoke/styles') return json([builtinSaved()]);
      if (u.endsWith('/lyrics/fetch-translation')) {
        api.calls.push({ method: 'POST', url: u, body: null });
        return json({ ...fixturePV(), paired: 3 });
      }
      if (u === '/api/karaoke/theme') {
        const b = JSON.parse(String(init!.body));
        api.calls.push({ method: 'POST', url: u, body: b });
        return json({ palette: {}, style: { ...b.base, text: { ...b.base.text, color_sung: b.color }, glow: { ...b.base.glow, enabled: b.template === 'glow' },
          theme: { template: b.template, color: b.color, secondary: b.secondary ?? '' } } });
      }
      if (u.endsWith('/karaoke/info')) {
        if (init?.method === 'PUT') {
          const body = JSON.parse(String(init.body));
          api.calls.push({ method: 'PUT', url: u, body });
          info.text = body.text;
        }
        return json(info);
      }
      if (u.endsWith('/karaoke') && init?.method === 'PUT') {
        api.calls.push({ method: 'PUT', url: u, body: JSON.parse(String(init.body)) });
        return json(DEFAULT_STYLE);
      }
      if (u.endsWith('/karaoke') && (!init || init.method === 'GET' || !init.method)) return json(DEFAULT_STYLE);
      if (u.endsWith('/karaoke/preview-clip')) {
        api.calls.push({ method: 'POST', url: u, body: JSON.parse(String(init!.body)) });
        return new Response(new Blob(['mp4']), { status: 200, headers: { 'Content-Type': 'video/mp4' } });
      }
      if (u.endsWith('/karaoke/preview')) {
        api.calls.push({ method: 'POST', url: u, body: JSON.parse(String(init!.body)) });
        return new Response(new Blob(['png']), { status: 200, headers: { 'Content-Type': 'image/png' } });
      }
      if (u.endsWith('/karaoke/background-sync/suggest')) {
        api.calls.push({ method: 'POST', url: u, body: null });
        return json({ stretch: 1.0419, offset_s: -0.5, ratio: 0.9598, confident: true, reason: '',
          residual_ms: 131, inliers: 79, windows: 120, fixed_offset_ms: -201, fixed_within_100ms: 0.05, votes: [] });
      }
      if (u.endsWith('/karaoke/burn')) {
        api.calls.push({ method: 'POST', url: u, body: JSON.parse(String(init!.body)) });
        return json({ id: 'jb', kind: 'burn', project_id: PID, status: 'queued', progress: 0, message: '', error: null, created: 'z', finished: null, output: null });
      }
      if (u === '/api/jobs/jb/cancel') {
        api.calls.push({ method: 'POST', url: u, body: null });
        return json({ id: 'jb', kind: 'burn', project_id: PID, status: 'cancelled', progress: 0, message: '已取消', error: null, created: 'z', finished: 'z', output: null });
      }
      return base(url, init);
    });
    return api;
  }

  it('renders, previews the selected line and saves preset changes', async () => {
    seedStore('karaoke');
    const api = karaokeServer();
    (URL as any).createObjectURL = vi.fn(() => 'blob:x');
    (URL as any).revokeObjectURL = vi.fn();
    const { KaraokePage } = await import('./Karaoke');
    renderUI(<KaraokePage />);
    expect(await screen.findByRole('heading', { level: 1, name: '卡拉OK字幕' })).toBeInTheDocument();
    await waitFor(() => expect(api.calls.some((c) => c.url.endsWith('/karaoke/preview'))).toBe(true), { timeout: 2000 });
    const first = api.calls.find((c) => c.url.endsWith('/karaoke/preview'))!;
    expect(first.body.style.text.size).toBe(88);
    expect(first.body.t_ms).toBeGreaterThan(0);

    // turning on translations refreshes the preview (it used to look unchanged: no translation stored)
    const n0 = api.calls.filter((c) => c.url.endsWith('/karaoke/preview')).length;
    await userEvent.click(screen.getByRole('tab', { name: '翻译' }));
    await userEvent.click(screen.getByRole('switch', { name: /显示翻译字幕/ }));
    await waitFor(() => expect(api.calls.filter((c) => c.url.endsWith('/karaoke/preview')).length).toBeGreaterThan(n0), { timeout: 2000 });
    expect(api.calls.filter((c) => c.url.endsWith('/karaoke/preview')).at(-1)!.body.style.translation.enabled).toBe(true);
    await waitFor(() => expect(api.find('PUT', '/karaoke').at(-1)?.body.translation.enabled).toBe(true), { timeout: 2000 });
    // this project has no translations yet: say so, and offer to fetch them from the platform
    expect(screen.getByText(/还没有翻译/)).toBeInTheDocument()
  });

  it('colour template: re-derives the colours, and shows 自定义 after a colour is changed by hand', async () => {
    seedStore('karaoke');
    const api = karaokeServer();
    (URL as any).createObjectURL = vi.fn(() => 'blob:x');
    (URL as any).revokeObjectURL = vi.fn();
    const { KaraokePage } = await import('./Karaoke');
    renderUI(<KaraokePage />);
    await screen.findByRole('heading', { level: 1, name: '卡拉OK字幕' });
    // a new project's colours were set by hand
    expect(await screen.findByText('自定义')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('radio', { name: '荧光' }));
    await waitFor(() => expect(api.find('POST', '/api/karaoke/theme').at(-1)?.body).toMatchObject({ template: 'glow', secondary: null }));
    expect(api.find('POST', '/api/karaoke/theme').at(-1)!.body.base.text.size).toBe(88);  // applied on top of this style
    await userEvent.click(screen.getByRole('button', { name: '主色 #2F80ED' }));
    await waitFor(() => expect(api.find('PUT', '/karaoke').at(-1)?.body.theme).toEqual({ template: 'glow', color: '#2F80ED', secondary: '' }), { timeout: 2000 });
    expect(screen.queryByText('自定义')).toBeNull();
    expect(screen.getByRole('radio', { name: '荧光' })).toBeChecked();
    // a layout change keeps the template …
    await userEvent.click(screen.getByRole('tab', { name: '歌词' }));
    await userEvent.click(screen.getAllByRole('switch', { name: '粗体' })[0]);
    expect(screen.queryByText('自定义')).toBeNull();
    // … a colour changed by hand does not
    await userEvent.click(screen.getByRole('tab', { name: '配色' }));
    fireEvent.change(screen.getByLabelText('已唱（扫光）'), { target: { value: '#00ff00' } });
    expect(await screen.findByText('自定义')).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: '荧光' })).not.toBeChecked();
    await waitFor(() => expect(api.find('PUT', '/karaoke').at(-1)?.body.theme).toBeNull(), { timeout: 2000 });
  });

  it('song info card: pick lines, then edit the text freely', async () => {
    seedStore('karaoke');
    const api = karaokeServer();
    (URL as any).createObjectURL = vi.fn(() => 'blob:x');
    (URL as any).revokeObjectURL = vi.fn();
    const { KaraokePage } = await import('./Karaoke');
    renderUI(<KaraokePage />);
    await userEvent.click(await screen.findByRole('tab', { name: '歌曲信息' }));
    await userEvent.click(screen.getByRole('switch', { name: '显示歌曲信息（开头，以及结尾）' }));
    // the song data shows next to each line; the text follows the ticks
    expect(screen.getByText('STARLIGHT MASTER 13')).toBeInTheDocument();
    const box = screen.getByRole('textbox', { name: '歌曲信息文字' });
    expect(box).toHaveValue('わたぐも\n黒沢ともよ');
    await userEvent.click(screen.getByRole('checkbox', { name: '显示专辑' }));
    expect(box).toHaveValue('わたぐも\n黒沢ともよ\nSTARLIGHT MASTER 13');
    await waitFor(() => expect(api.find('PUT', '/karaoke').at(-1)?.body.info).toMatchObject({ enabled: true, fields: ['title', 'artist', 'album'] }), { timeout: 2000 });
    // jump the preview to the card
    await userEvent.click(screen.getByRole('button', { name: '看歌曲信息' }));
    await waitFor(() => expect(api.calls.filter((c) => c.url.endsWith('/karaoke/preview')).at(-1)!.body.t_ms).toBe(1700), { timeout: 2000 });
    // free text: saved to the project, the ticks stop applying until reset
    await userEvent.clear(box);
    await userEvent.type(box, 'わたぐも{Enter}赤城みりあ');
    await waitFor(() => expect(api.find('PUT', '/karaoke/info').at(-1)?.body.text).toBe('わたぐも\n赤城みりあ'), { timeout: 2000 });
    const infoSection = document.querySelector('section[data-section=info]') as HTMLElement;
    expect(await within(infoSection).findByText('自定义')).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: '显示专辑' })).toBeDisabled();
    await userEvent.click(screen.getByRole('button', { name: /恢复为按勾选自动生成/ }));
    await waitFor(() => expect(api.find('PUT', '/karaoke/info').at(-1)?.body.text).toBeNull());
    expect(screen.getByRole('textbox', { name: '歌曲信息文字' })).toHaveValue('わたぐも\n黒沢ともよ\nSTARLIGHT MASTER 13');
  });

  it('burn sends the chosen options', async () => {
    seedStore('karaoke');
    const api = karaokeServer();
    const { KaraokePage } = await import('./Karaoke');
    renderUI(<KaraokePage />);
    await userEvent.click(await screen.findByRole('button', { name: /一键烧录/ }));
    await waitFor(() => expect(api.calls.some((c) => c.url.endsWith('/karaoke/burn'))).toBe(true));
    expect(api.calls.find((c) => c.url.endsWith('/karaoke/burn'))!.body).toEqual({
      background: 'auto', audios: ['original'], quality: 'standard', vocal_keep_pct: 20, splice: false,
      pitch_overlay: false, background_offset_s: 0, background_stretch: 1,
    });
  });

  it('can cancel a running video burn', async () => {
    seedStore('karaoke');
    const api = karaokeServer();
    const { KaraokePage } = await import('./Karaoke');
    renderUI(<KaraokePage />);
    await userEvent.click(await screen.findByRole('button', { name: /一键烧录/ }));
    await userEvent.click(await screen.findByRole('button', { name: '取消烧录' }));
    await userEvent.click(screen.getByRole('button', { name: '确认取消烧录' }));
    await waitFor(() => expect(api.calls.some((c) => c.url.endsWith('/jobs/jb/cancel'))).toBe(true));
  });

  it('edits the background video offset, supports milliseconds and explains the sign in preview and burn', async () => {
    const pv = fixturePV();
    pv.view.picture = { source: 'background', kind: 'video', filename: 'bg.mp4', width: 1920, height: 1080 };
    seedStore('karaoke', pv);
    const api = karaokeServer();
    const { KaraokePage } = await import('./Karaoke');
    renderUI(<KaraokePage />);
    const help = await screen.findByRole('button', { name: '背景视频偏移用法' });
    await userEvent.hover(help);
    expect(await screen.findByText(/负数开头加黑屏/)).toBeInTheDocument();
    // the live-video path is marked as the recommended one
    expect(screen.getByText(/★ 推荐 · Live 视频合成/)).toBeInTheDocument();

    await userEvent.clear(screen.getByRole('spinbutton', { name: '背景视频偏移量' }));
    await userEvent.type(screen.getByRole('spinbutton', { name: '背景视频偏移量' }), '-500');
    await userEvent.selectOptions(await screen.findByRole('combobox', { name: '背景视频偏移单位' }), 'ms');
    await userEvent.click(screen.getByRole('checkbox', { name: '应用背景视频偏移' }));
    await waitFor(() => expect(api.calls.filter((c) => c.url.endsWith('/karaoke/preview')).at(-1)?.body.background_offset_s).toBe(-0.5));
    await userEvent.click(screen.getByRole('button', { name: /一键烧录/ }));
    await waitFor(() => expect(api.calls.filter((c) => c.url.endsWith('/karaoke/burn')).at(-1)?.body.background_offset_s).toBe(-0.5));
  });

  it('auto-aligns the background picture: offset and stretch, both kept editable', async () => {
    const pv = fixturePV();
    pv.view.picture = { source: 'background', kind: 'video', filename: 'bg.mp4', width: 1920, height: 1080 };
    seedStore('karaoke', pv);
    const api = karaokeServer();
    const { KaraokePage } = await import('./Karaoke');
    renderUI(<KaraokePage />);
    await userEvent.selectOptions(await screen.findByRole('combobox', { name: '背景视频偏移单位' }), 'ms');
    await userEvent.click(await screen.findByRole('button', { name: '自动对齐' }));
    await waitFor(() => expect(api.calls.some((c) => c.url.endsWith('/karaoke/background-sync/suggest'))).toBe(true));
    expect(screen.getByRole('spinbutton', { name: '背景视频偏移量' })).toHaveValue(-500);
    // the detected tempo: the live take runs fast, so the picture is stretched back
    expect(screen.getByRole('spinbutton', { name: '背景视频拉伸' })).toHaveValue(1.0419);
    expect(screen.getByRole('checkbox', { name: '应用背景视频偏移' })).toBeChecked();
    await waitFor(() => expect(api.calls.filter((c) => c.url.endsWith('/karaoke/preview')).at(-1)?.body.background_stretch).toBe(1.0419));
    await userEvent.click(screen.getByRole('button', { name: /一键烧录/ }));
    await waitFor(() => expect(api.calls.filter((c) => c.url.endsWith('/karaoke/burn')).at(-1)?.body.background_stretch).toBe(1.0419));

    // both cells stay under the user's control
    await userEvent.clear(screen.getByRole('spinbutton', { name: '背景视频偏移量' }));
    await userEvent.type(screen.getByRole('spinbutton', { name: '背景视频偏移量' }), '250');
    await userEvent.clear(screen.getByRole('spinbutton', { name: '背景视频拉伸' }));
    await userEvent.type(screen.getByRole('spinbutton', { name: '背景视频拉伸' }), '1.02');
    expect(screen.getByRole('spinbutton', { name: '背景视频偏移量' })).toHaveValue(250);
    expect(screen.getByRole('spinbutton', { name: '背景视频拉伸' })).toHaveValue(1.02);
  });

  it.each(['1.0419', '3'])('ignores disabled background timing in preview and burn (stretch %s)', async (stretch) => {
    const pv = fixturePV();
    pv.view.picture = { source: 'background', kind: 'video', filename: 'bg.mp4', width: 1920, height: 1080 };
    seedStore('karaoke', pv);
    const api = karaokeServer();
    const { KaraokePage } = await import('./Karaoke');
    renderUI(<KaraokePage />);
    await userEvent.click(await screen.findByRole('button', { name: '自动对齐' }));
    const preview = () => api.find('POST', '/karaoke/preview').at(-1)?.body;
    await waitFor(() => expect(preview()).toMatchObject({ background_offset_s: -0.5, background_stretch: 1.0419 }));
    fireEvent.change(screen.getByRole('spinbutton', { name: '背景视频拉伸' }), { target: { value: stretch } });
    await userEvent.click(screen.getByRole('checkbox', { name: '应用背景视频偏移' }));
    const reset = { background_offset_s: 0, background_stretch: 1 };
    await waitFor(() => expect(preview()).toMatchObject(reset));
    await userEvent.click(screen.getByRole('button', { name: /一键烧录/ }));
    await waitFor(() => expect(api.find('POST', '/karaoke/burn').at(-1)?.body).toMatchObject(reset));
  });

  it('enables pitch curve and note labels only when requested', async () => {
    seedStore('karaoke');
    const api = karaokeServer();
    const { KaraokePage } = await import('./Karaoke');
    renderUI(<KaraokePage />);
    const toggle = await screen.findByRole('checkbox', { name: '显示音高曲线和音名' });
    expect(toggle).not.toBeChecked();
    await userEvent.click(toggle);
    await userEvent.click(screen.getByRole('button', { name: /一键烧录/ }));
    await waitFor(() => expect(api.calls.some((c) => c.url.endsWith('/karaoke/burn'))).toBe(true));
    expect(api.calls.find((c) => c.url.endsWith('/karaoke/burn'))!.body).toMatchObject({ pitch_overlay: true });
  });

  it('plays an independent looping preview and releases it when returning to stills', async () => {
    seedStore('karaoke');
    const api = karaokeServer();
    (URL as any).createObjectURL = vi.fn(() => 'blob:preview');
    (URL as any).revokeObjectURL = vi.fn();
    const { KaraokePage } = await import('./Karaoke');
    renderUI(<KaraokePage />);
    await userEvent.click(await screen.findByRole('button', { name: /生成有声动态预览/ }));
    const video = await screen.findByLabelText('有声动态字幕预览') as HTMLVideoElement;
    expect(video.loop && video.controls).toBe(true);
    fireEvent.change(screen.getByLabelText('动态预览速度'), { target: { value: '0.5' } });
    expect(video.playbackRate).toBe(0.5);
    expect(api.find('POST', '/karaoke/burn')).toHaveLength(0);
    await userEvent.click(screen.getByRole('button', { name: '返回单帧' }));
    expect(video).not.toBeInTheDocument();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:preview');
  });

  it('manual splice ranges go into the burn body', async () => {
    seedStore('karaoke');
    const api = karaokeServer();
    const { KaraokePage } = await import('./Karaoke');
    renderUI(<KaraokePage />);
    await userEvent.click(await screen.findByRole('button', { name: '伴唱', pressed: false }));
    await userEvent.click(screen.getByRole('checkbox', { name: '无人声段保留原曲' }));
    await userEvent.click(screen.getByRole('radio', { name: '手动指定' }));
    await userEvent.click(screen.getByRole('button', { name: '添加时间段' }));
    await userEvent.type(screen.getByRole('textbox', { name: '开始' }), '1:10');
    await userEvent.type(screen.getByRole('textbox', { name: '结束' }), '1:35');
    await userEvent.click(screen.getByRole('button', { name: /一键烧录/ }));
    await waitFor(() => expect(api.calls.some((c) => c.url.endsWith('/karaoke/burn'))).toBe(true));
    expect(api.calls.find((c) => c.url.endsWith('/karaoke/burn'))!.body).toMatchObject({ splice: true, splice_ranges: [['1:10', '1:35']] });
  });

  it('reduced vocals shows its own level control and burns with it', async () => {
    seedStore('karaoke');
    const api = karaokeServer();
    (URL as any).createObjectURL = vi.fn(() => 'blob:x');
    (URL as any).revokeObjectURL = vi.fn();
    const { KaraokePage } = await import('./Karaoke');
    renderUI(<KaraokePage />);
    await screen.findByRole('button', { name: /一键烧录/ });
    expect(screen.queryByRole('textbox', { name: '人声保留（输入数值）' })).toBeNull();
    // the option no longer shows the Export page's mix level
    const mix = screen.getByRole('button', { name: '降低人声', pressed: false });
    await userEvent.click(mix);  // with 原唱: two videos
    expect(screen.getByRole('button', { name: '原唱', pressed: true })).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: '人声保留（输入数值）' })).toHaveValue('20');
    await waitFor(() => expect(api.calls.filter((c) => c.url.endsWith('/karaoke/preview')).length).toBeGreaterThan(0), { timeout: 2000 });
    const previews = api.calls.filter((c) => c.url.endsWith('/karaoke/preview')).length;
    const box = screen.getByRole('textbox', { name: '人声保留（输入数值）' });
    await userEvent.click(box);
    await new Promise((r) => setTimeout(r, 30)); // the field selects its text on the next frame
    await userEvent.keyboard('35{Enter}');
    await waitFor(() => expect(api.find('PUT', '/karaoke').at(-1)?.body.output.vocal_keep_pct).toBe(35), { timeout: 2000 });
    await new Promise((r) => setTimeout(r, 500));
    // changing the audio level does not re-render the picture
    expect(api.calls.filter((c) => c.url.endsWith('/karaoke/preview')).length).toBe(previews);
    await userEvent.click(screen.getByRole('button', { name: /一键烧录/ }));
    await waitFor(() => expect(api.calls.some((c) => c.url.endsWith('/karaoke/burn'))).toBe(true));
    expect(api.calls.find((c) => c.url.endsWith('/karaoke/burn'))!.body).toMatchObject({ audios: ['original', 'mix'], vocal_keep_pct: 35 });
  });
});
