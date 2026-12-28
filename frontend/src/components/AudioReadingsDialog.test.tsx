import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import type { AppSettings, AsrPresetInfo, AudioReadingOutput, KaraokeStyle, PipelineTask } from '@/lib/types';
import { useApp } from '@/store/app';
import { useSimple } from '@/store/simple';
import { useLibrary } from '@/store/styles';
import { fixtureInfo, fixturePV, mockApi, renderUI } from '@/test/helpers';
import { builtinSaved, defaultStyle } from '@/test/style';
import { SimpleHome } from '@/pages/simple/SimpleHome';
import { SimpleSettings } from '@/pages/simple/SimpleSettings';
import { AudioReadingsDialog } from './AudioReadingsDialog';

const STYLE: KaraokeStyle = defaultStyle();

const SETTINGS: AppSettings = {
  version: 1,
  ai: { enabled: false, provider: 'manual', model: '', base_url: 'https://api.openai.com/v1', api_key_env: 'OPENAI_API_KEY', timeout_s: 600, lang_hint: '', has_api_key: false, env_key_present: false },
  simple: {
    default_mode: 'plain', separate: true, separation_preset: 'melband-roformer', separation_device: 'auto',
    audio_readings: false, asr_preset: 'mms-dict', asr_device: 'auto', calibration: 'manual',
    karaoke: STYLE, auto_export: true, video_audio: ['original'], vocal_keep_pct: 20, quality: 'standard',
    task_style: { source: 'default', template: 'glow', color: '#FF8A1E', secondary: '', saved_id: '', translation: null, song_info: null, ruby: 'style', video_audio: null },
  },
};

const PRESETS: AsrPresetInfo[] = [
  {
    name: 'mms-dict',
    model_id: 'NextFire/mms-300m-ForcedAligner-karaoke-ja-Latn',
    label: '内置歌声词典优选（推荐 · 免额外下载）',
    size_hint: '已内置',
    license: 'CC-BY-NC-SA-4.0',
    output_script: 'mms_dict',
    engine: 'mms_dict',
    requires_download: false,
    downloaded: true,
    local_path: null,
    notes: '免下载',
  },
  {
    name: 'kana-whisper',
    model_id: 'sbintuitions/kana-whisper',
    label: 'Kana Whisper（假名直出 · 补抓当て字）',
    size_hint: '约 3.2 GB',
    license: 'MIT',
    output_script: 'kana',
    engine: 'whisper',
    requires_download: true,
    downloaded: false,
    local_path: null,
    notes: '假名直出',
  },
  {
    name: 'qwen2.5-omni',
    model_id: 'Qwen/Qwen2.5-Omni-3B',
    label: 'Qwen2.5-Omni 3B（多模态 · 照歌词听读音）',
    size_hint: '约 7 GB',
    license: 'Apache-2.0',
    output_script: 'mixed',
    engine: 'qwen2_5_omni',
    requires_download: true,
    downloaded: false,
    local_path: null,
    notes: '多模态听音',
  },
  {
    name: 'qwen3-asr',
    model_id: 'Qwen/Qwen3-ASR-1.7B',
    label: 'Qwen3-ASR 1.7B（歌声强抗噪 ASR）',
    size_hint: '约 3.5 GB',
    license: 'Apache-2.0',
    output_script: 'mixed',
    engine: 'qwen3_asr',
    requires_download: true,
    downloaded: false,
    local_path: null,
    notes: '歌声抗噪 ASR',
  },
];

const finishedTask = (): PipelineTask => ({
  id: 't_done',
  created: '2026-12-08T10:00:00+00:00',
  finished: '2026-12-08T10:05:00+00:00',
  name: '初恋',
  mode: 'plain',
  media_filename: 'song.mp4',
  lyrics_kind: 'text',
  lyrics_input: 'この運命を',
  status: 'succeeded',
  project_id: 'p1',
  stages: ['import', 'lyrics', 'readings', 'separate', 'calibrate', 'align', 'export'].map((k) => ({
    key: k, label: k, status: 'done', progress: 1, message: '',
  })),
  progress: 1,
  message: '完成',
  error: null,
  detail: null,
  warnings: [],
  outputs: { video: { filename: 'out.mp4', url: '/api/projects/p1/exports/out.mp4' } },
});

function seed(settings = SETTINGS, tasks: PipelineTask[] = []) {
  useLibrary.setState({ saved: null });
  useSimple.setState({ ui: 'simple', page: 'home', settings: structuredClone(settings), providers: null, tasks, ownTasks: [] });
  useApp.setState({ info: fixtureInfo(), pid: null, pv: null, jobs: {}, jobHistory: {}, toasts: [] });
}

beforeEach(() => localStorage.clear());

describe('audio-grounded readings UI', () => {
  it('SimpleHome pre-start toggle sends audio_readings=true when creating a task', async () => {
    seed();
    let stored = structuredClone(SETTINGS);
    const api = mockApi({
      'GET /api/tasks': () => [],
      'GET /api/karaoke/styles': () => [builtinSaved()],
      'POST /api/karaoke/theme': () => ({ palette: {}, style: STYLE }),
      'PUT /api/settings': (c) => {
        stored = { ...stored, simple: { ...stored.simple, ...c.body.simple } };
        return stored;
      },
      'POST /api/tasks': () => finishedTask(),
    });

    const { container } = renderUI(<SimpleHome />);
    const sw = screen.getByRole('switch', { name: /听音注音/ });
    expect(sw).toHaveAttribute('aria-checked', 'false');
    await userEvent.click(sw);
    await waitFor(() => expect(api.find('PUT', '/api/settings')).toHaveLength(1));
    expect(api.find('PUT', '/api/settings')[0].body.simple.audio_readings).toBe(true);

    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    await userEvent.upload(fileInput, new File(['abc'], 'song.mp4', { type: 'video/mp4' }));
    await userEvent.type(screen.getByRole('textbox', { name: /音乐链接或歌词/ }), 'この運命を');
    await userEvent.click(screen.getByRole('button', { name: /开始制作/ }));

    await waitFor(() => expect(api.find('POST', '/api/tasks')).toHaveLength(1));
    const fd = api.find('POST', '/api/tasks')[0].body as FormData;
    expect(fd.get('audio_readings')).toBe('true');
  });

  it('SimpleHome finished task card shows 听音重标 button and triggers apply + reexport', async () => {
    const pv = fixturePV();
    pv.project.id = 'p1';
    const doneTask = finishedTask();
    let presetDownloaded = false;

    const audioOut: AudioReadingOutput = {
      report_id: 'aud_1',
      report: {
        ok: true,
        snapshot_match: true,
        warnings: [],
        errors: [],
        lines: [{
          line_id: 'L1',
          status: 'ok',
          reasons: [],
          diff: [
            { surface: 'この', old_reading: 'この', new_reading: 'この', old_units: ['こ', 'の'], new_units: ['こ', 'の'] },
            { surface: '運命', old_reading: 'うんめい', new_reading: 'さだめ', old_units: ['う', 'ん', 'め', 'い'], new_units: ['さ', 'だ', 'め'] },
          ],
        }],
      },
      audio_meta: {
        audio_asset_id: 'a1',
        audio_role: 'vocals',
        preset: 'kana-whisper',
        device: 'cpu',
        elapsed_s: 1.2,
        warnings: [],
        lines: {
          L1: {
            start_ms: 500,
            end_ms: 2100,
            heard_kana: 'このさだめ',
            anchor_quality: 1.0,
            confidence: 'high',
            segments: [{
              seg_index: 1,
              surface: '運命',
              old_reading: 'うんめい',
              new_reading: 'さだめ',
              heard_reading: 'さだめ',
              match_kind: 'dict',
              confidence: 'high',
              old_score: -5.2,
              new_score: -0.4,
              delta_score: 4.8,
              katakana: false,
            }],
          },
        },
      },
    };

    seed(SETTINGS, [doneTask]);
    const api = mockApi({
      'GET /api/tasks': () => [doneTask],
      'GET /api/asr/presets': () => PRESETS.map((p) => (p.name === 'kana-whisper' ? { ...p, downloaded: presetDownloaded } : p)),
      'POST /api/asr/download': () => {
        presetDownloaded = true;
        return { id: 'jdl', kind: 'asr-download', project_id: null, status: 'succeeded', progress: 1, message: '完成', error: null, created: 'z', finished: 'z', output: { preset: 'kana-whisper', downloaded: true } };
      },
      'POST /api/projects/p1/readings/audio/apply': () => ({ ...pv, summary: { applied: ['L1'], unchanged: [], skipped: [] } }),
      'POST /api/projects/p1/readings/audio': () => ({ id: 'jaud', kind: 'audio-readings', project_id: 'p1', status: 'succeeded', progress: 1, message: '完成', error: null, created: 'z', finished: 'z', output: audioOut }),
      'POST /api/tasks/t_done/reexport': () => ({ ...doneTask, status: 'queued' }),
    });

    renderUI(<SimpleHome />);
    const btn = await screen.findByRole('button', { name: /听音重标/ });
    await userEvent.click(btn);

    const dialog = await screen.findByRole('dialog');
    // Select kana-whisper which is not downloaded yet: download button is visible
    const sel = await within(dialog).findByRole('combobox', { name: '语音识别模型' });
    await userEvent.selectOptions(sel, 'kana-whisper');
    const dlBtn = await within(dialog).findByRole('button', { name: /下载模型/ });
    await userEvent.click(dlBtn);
    await waitFor(() => expect(api.find('POST', '/api/asr/download')).toHaveLength(1));

    // Now analyze
    const runBtn = await within(dialog).findByRole('button', { name: /开始听音识别/ });
    await waitFor(() => expect(runBtn).not.toBeDisabled());
    await userEvent.click(runBtn);

    expect(await within(dialog).findByText(/このさだめ/)).toBeInTheDocument();
    expect(within(dialog).getByText(/高置信/)).toBeInTheDocument();

    const reexportBtn = within(dialog).getByRole('button', { name: /应用并重新生成视频/ });
    await userEvent.click(reexportBtn);

    await waitFor(() => expect(api.find('POST', '/api/projects/p1/readings/audio/apply')).toHaveLength(1));
    expect(api.find('POST', '/api/projects/p1/readings/audio/apply')[0].body.line_ids).toEqual(['L1']);
    await waitFor(() => expect(api.find('POST', '/api/tasks/t_done/reexport')).toHaveLength(1));
  });

  it.each(['high', 'medium'])('only preselects high confidence in single-line review (%s)', async (confidence) => {
    const pv = fixturePV();
    pv.project.id = 'p2';
    seed();
    const api = mockApi({
      'GET /api/asr/presets': () => PRESETS,
      'POST /api/projects/p2/readings/audio/apply': () => ({ ...pv, summary: { applied: ['L1'], unchanged: [], skipped: [] } }),
      'POST /api/projects/p2/readings/audio': () => ({
        id: 'j2',
        kind: 'audio-readings',
        project_id: 'p2',
        status: 'succeeded',
        progress: 1,
        message: '完成',
        error: null,
        created: 'z',
        finished: 'z',
        output: {
          report_id: 'aud_2',
          report: { ok: true, snapshot_match: true, warnings: [], errors: [], lines: [{ line_id: 'L1', status: 'ok', reasons: [], diff: [{ surface: '明日', old_reading: 'あした', new_reading: 'あす', old_units: ['あ', 'し', 'た'], new_units: ['あ', 'す'] }] }] },
          audio_meta: {
            audio_asset_id: 'a1', audio_role: 'vocals', preset: 'mms-dict', device: 'cpu', elapsed_s: 0.4, warnings: [],
            lines: { L1: { start_ms: 0, end_ms: 1000, heard_kana: '', anchor_quality: 1.0, confidence, segments: [{ seg_index: 0, surface: '明日', old_reading: 'あした', new_reading: 'あす', heard_reading: 'あす', match_kind: 'mms_dict', confidence, old_score: -3.0, new_score: -0.5, delta_score: 2.5, katakana: false }] } },
          },
        },
      }),
    });

    let closed = false;
    renderUI(<AudioReadingsDialog projectId="p2" initialLineIds={['L1']} onClose={() => { closed = true; }} />);
    const sel = await screen.findByRole('combobox', { name: '语音识别模型' });
    await userEvent.selectOptions(sel, 'mms-dict');
    await userEvent.click(screen.getByRole('button', { name: /开始听音识别/ }));
    expect(await screen.findByText('あす')).toBeInTheDocument();
    expect(screen.getByText('词典优选')).toBeInTheDocument();
    if (confidence === 'medium') {
      expect(screen.getByRole('button', { name: /应用所选 0 行/ })).toBeDisabled();
      await userEvent.click(screen.getAllByRole('checkbox').at(-1)!);
    }
    await userEvent.click(screen.getByRole('button', { name: /应用所选 1 行/ }));
    await waitFor(() => expect(api.find('POST', '/api/projects/p2/readings/audio/apply')).toHaveLength(1));
    await waitFor(() => expect(closed).toBe(true));
  });

  it('hides rejected segments and rejected-only lines by default and reveals them when expanded', async () => {
    const pv = fixturePV();
    pv.project.id = 'p3';
    seed();
    mockApi({
      'GET /api/asr/presets': () => PRESETS,
      'POST /api/projects/p3/readings/audio': () => ({
        id: 'j3',
        kind: 'audio-readings',
        project_id: 'p3',
        status: 'succeeded',
        progress: 1,
        message: '完成',
        error: null,
        created: 'z',
        finished: 'z',
        output: {
          report_id: 'aud_3',
          report: {
            ok: true,
            snapshot_match: true,
            warnings: [],
            errors: [],
            lines: [
              {
                line_id: 'L1',
                status: 'ok',
                reasons: [],
                diff: [
                  { surface: 'この', old_reading: 'この', new_reading: 'この', old_units: ['こ', 'の'], new_units: ['こ', 'の'] },
                  { surface: '運命', old_reading: 'うんめい', new_reading: 'さだめ', old_units: ['う', 'ん', 'め', 'い'], new_units: ['さ', 'だ', 'め'] },
                  { surface: '光', old_reading: 'ひかり', new_reading: 'ひかり', old_units: ['ひ', 'か', 'り'], new_units: ['ひ', 'か', 'り'] },
                ],
              },
              {
                line_id: 'L2',
                status: 'ok',
                reasons: [],
                diff: [
                  { surface: '空へ', old_reading: 'そらえ', new_reading: 'そらえ', old_units: ['そ', 'ら', 'え'], new_units: ['そ', 'ら', 'え'] },
                ],
              },
            ],
          },
          audio_meta: {
            audio_asset_id: 'a1',
            audio_role: 'vocals',
            preset: 'mms-dict',
            device: 'cpu',
            elapsed_s: 0.4,
            warnings: [],
            lines: {
              L1: {
                start_ms: 0,
                end_ms: 1500,
                heard_kana: 'このさだめひかりん',
                anchor_quality: 1.0,
                confidence: 'high',
                segments: [
                  { seg_index: 1, surface: '運命', old_reading: 'うんめい', new_reading: 'さだめ', heard_reading: 'さだめ', match_kind: 'dict', confidence: 'high', old_score: -4.0, new_score: -0.4, delta_score: 3.6, katakana: false },
                  { seg_index: 2, surface: '光', old_reading: 'ひかり', new_reading: 'ひかりん', heard_reading: 'ひかりん', match_kind: 'open_asr', confidence: 'rejected', old_score: -0.3, new_score: -2.0, delta_score: -1.7, katakana: false },
                ],
              },
              L2: {
                start_ms: 2000,
                end_ms: 3500,
                heard_kana: 'そらあ',
                anchor_quality: 0.8,
                confidence: 'unchanged',
                segments: [
                  { seg_index: 0, surface: '空', old_reading: 'そら', new_reading: 'そらあ', heard_reading: 'そらあ', match_kind: 'open_asr', confidence: 'rejected', old_score: -0.4, new_score: -2.5, delta_score: -2.1, katakana: false },
                ],
              },
            },
          },
        },
      }),
    });

    renderUI(<AudioReadingsDialog projectId="p3" onClose={() => undefined} />);
    await userEvent.selectOptions(await screen.findByRole('combobox', { name: '语音识别模型' }), 'mms-dict');
    await userEvent.click(screen.getByRole('button', { name: /开始听音识别/ }));

    expect(await screen.findByText('さだめ')).toBeInTheDocument();
    expect(screen.queryByText('ひかりん')).not.toBeInTheDocument();
    expect(screen.queryByText('そらあ')).not.toBeInTheDocument();
    expect(screen.queryByText('空へ')).not.toBeInTheDocument();
    expect(screen.queryByText('未通过验证')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /应用所选 1 行/ })).toBeInTheDocument();

    const expandBtn = screen.getByRole('button', { name: /查看未通过验证的识别项/ });
    expect(expandBtn).toHaveAttribute('aria-expanded', 'false');
    await userEvent.click(expandBtn);

    expect(screen.getByRole('button', { name: /收起未通过验证的识别项/ })).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('ひかりん')).toBeInTheDocument();
    expect(screen.getAllByText('そらあ').length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText('空へ')).toBeInTheDocument();
    expect(screen.getAllByText('未通过验证')).toHaveLength(2);
    expect(screen.getByRole('button', { name: /应用所选 1 行/ })).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: /收起未通过验证的识别项/ }));
    expect(screen.queryByText('ひかりん')).not.toBeInTheDocument();
    expect(screen.queryByText('そらあ')).not.toBeInTheDocument();
    expect(screen.queryByText('空へ')).not.toBeInTheDocument();
    expect(screen.queryByText('未通过验证')).not.toBeInTheDocument();
  });

  it('cancel acknowledges immediately and does not repeat the request while the job winds down', async () => {
    seed();
    const state = { cancelled: false, finished: false };
    const job = () => ({
      id: 'jc',
      kind: 'audio-readings',
      project_id: 'p4',
      status: state.finished ? 'cancelled' : 'running',
      progress: 0.2,
      message: state.cancelled ? '正在取消…' : '听音识别第 1/20 句…',
      error: null,
      created: 'z',
      finished: state.finished ? 'z' : null,
      output: null,
    });
    const api = mockApi({
      'GET /api/asr/presets': () => PRESETS,
      'POST /api/projects/p4/readings/audio': () => job(),
      'POST /api/jobs/jc/cancel': () => {
        state.cancelled = true;
        return { ...job(), status: 'running', message: '正在取消…' };
      },
      'GET /api/jobs/jc': () => job(),
    });

    renderUI(<AudioReadingsDialog projectId="p4" onClose={() => undefined} />);
    await userEvent.selectOptions(await screen.findByRole('combobox', { name: '语音识别模型' }), 'mms-dict');
    await userEvent.click(screen.getByRole('button', { name: /开始听音识别/ }));

    await userEvent.click(await screen.findByRole('button', { name: '取消' }));
    await waitFor(() => expect(api.find('POST', '/api/jobs/jc/cancel')).toHaveLength(1));

    const cancellingBtn = await screen.findByRole('button', { name: '正在取消…' });
    expect(cancellingBtn).toBeDisabled();
    expect(screen.getAllByText('正在取消…').length).toBeGreaterThanOrEqual(2);
    await userEvent.click(cancellingBtn);
    expect(api.find('POST', '/api/jobs/jc/cancel')).toHaveLength(1);

    state.finished = true;
    await waitFor(() => expect(screen.queryByRole('button', { name: '正在取消…' })).not.toBeInTheDocument(), { timeout: 3000 });
    expect(screen.getByRole('button', { name: /开始听音识别/ })).not.toBeDisabled();
  });

  it('cancelling a queued job clears state at once and ignores stale queued polls', async () => {
    seed();
    let getCount = 0;
    const api = mockApi({
      'GET /api/asr/presets': () => PRESETS,
      'POST /api/projects/p4/readings/audio': () => ({
        id: 'jq',
        kind: 'audio-readings',
        project_id: 'p4',
        status: 'queued',
        progress: 0,
        message: '',
        error: null,
        created: 'z',
        finished: null,
        output: null,
      }),
      'POST /api/jobs/jq/cancel': () => ({
        id: 'jq',
        kind: 'audio-readings',
        project_id: 'p4',
        status: 'cancelled',
        progress: 0,
        message: '已取消',
        error: null,
        created: 'z',
        finished: 'z2',
        output: null,
      }),
      'GET /api/jobs/jq': () => {
        getCount += 1;
        // Stale response returning queued even after cancel finished
        return {
          id: 'jq',
          kind: 'audio-readings',
          project_id: 'p4',
          status: 'queued',
          progress: 0,
          message: '',
          error: null,
          created: 'z',
          finished: null,
          output: null,
        };
      },
    });

    renderUI(<AudioReadingsDialog projectId="p4" onClose={() => undefined} />);
    await userEvent.selectOptions(await screen.findByRole('combobox', { name: '语音识别模型' }), 'mms-dict');
    await userEvent.click(screen.getByRole('button', { name: /开始听音识别/ }));

    await userEvent.click(await screen.findByRole('button', { name: '取消' }));
    await waitFor(() => expect(screen.queryByRole('button', { name: '取消' })).not.toBeInTheDocument());
    expect(screen.queryByRole('button', { name: '正在取消…' })).not.toBeInTheDocument();
    expect(api.find('POST', '/api/jobs/jq/cancel')).toHaveLength(1);
    await new Promise((r) => setTimeout(r, 600));
    expect(screen.queryByRole('button', { name: '取消' })).not.toBeInTheDocument();
    expect(getCount).toBeLessThanOrEqual(1);
  });

  it('does not show error toast when cancel fails on an already-finished job and handles unmount mid-cancel', async () => {
    seed();
    let resolveCancel!: (v: unknown) => void;
    const cancelGate = new Promise((res) => { resolveCancel = res; });
    const finishedJob = {
      id: 'jf',
      kind: 'audio-readings',
      project_id: 'p4',
      status: 'failed',
      progress: 0.9,
      message: '失败',
      error: 'boom',
      created: 'z',
      finished: 'z2',
      output: null,
    };

    mockApi({
      'GET /api/asr/presets': () => PRESETS,
      'POST /api/projects/p4/readings/audio': () => ({
        id: 'jf',
        kind: 'audio-readings',
        project_id: 'p4',
        status: 'running',
        progress: 0.5,
        message: '听音识别中',
        error: null,
        created: 'z',
        finished: null,
        output: null,
      }),
      'POST /api/jobs/jf/cancel': () => {
        throw new Error('job already finished');
      },
      'GET /api/jobs/jf': () => finishedJob,
    });

    const view1 = renderUI(<AudioReadingsDialog projectId="p4" onClose={() => undefined} />);
    await userEvent.selectOptions(await screen.findByRole('combobox', { name: '语音识别模型' }), 'mms-dict');
    await userEvent.click(screen.getByRole('button', { name: /开始听音识别/ }));
    await userEvent.click(await screen.findByRole('button', { name: '取消' }));

    await waitFor(() => expect(screen.queryByRole('button', { name: '正在取消…' })).not.toBeInTheDocument());
    expect(useApp.getState().toasts.filter((t) => t.kind === 'error')).toHaveLength(0);
    view1.unmount();

    // Unmount mid-cancel without errors
    mockApi({
      'GET /api/asr/presets': () => PRESETS,
      'POST /api/projects/p4/readings/audio': () => ({
        id: 'ju',
        kind: 'audio-readings',
        project_id: 'p4',
        status: 'running',
        progress: 0.2,
        message: '运行中',
        error: null,
        created: 'z',
        finished: null,
        output: null,
      }),
      'POST /api/jobs/ju/cancel': () => cancelGate,
      'GET /api/jobs/ju': () => ({
        id: 'ju',
        kind: 'audio-readings',
        project_id: 'p4',
        status: 'running',
        progress: 0.2,
        message: '运行中',
        error: null,
        created: 'z',
        finished: null,
        output: null,
      }),
    });
    const view2 = renderUI(<AudioReadingsDialog projectId="p4" onClose={() => undefined} />);
    await userEvent.selectOptions(await screen.findByRole('combobox', { name: '语音识别模型' }), 'mms-dict');
    await userEvent.click(screen.getByRole('button', { name: /开始听音识别/ }));
    await userEvent.click(await screen.findByRole('button', { name: '取消' }));
    view2.unmount();
    resolveCancel({
      id: 'ju',
      kind: 'audio-readings',
      project_id: 'p4',
      status: 'cancelled',
      progress: 0.2,
      message: '已取消',
      error: null,
      created: 'z',
      finished: 'z2',
      output: null,
    });
    await new Promise((r) => setTimeout(r, 50));
  });

  it('allows selecting download source, recovering from failure, and importing local model with yellow warning', async () => {
    seed();
    let presetDownloaded = false;
    const api = mockApi({
      'GET /api/asr/presets': () => PRESETS.map((p) => (
        p.name === 'kana-whisper'
          ? { ...p, downloaded: presetDownloaded, manual_dir: 'C:\\MiliKara\\models\\asr\\kana-whisper', models_dir: 'C:\\MiliKara\\models\\asr' }
          : p
      )),
      'PUT /api/settings': () => SETTINGS,
      'POST /api/asr/download': () => ({
        id: 'jdl',
        kind: 'asr-download',
        project_id: null,
        status: 'failed',
        progress: 0.1,
        message: '失败',
        error: '连接超时',
        created: 'z',
        finished: 'z2',
        output: null,
      }),
      'POST /api/asr/local/pick': () => ({ cancelled: false, path: 'D:\\USB\\whisper-small' }),
      'POST /api/asr/local/inspect': () => ({
        valid: true,
        preset: 'kana-whisper',
        detected_preset: 'kana-whisper',
        resolved_path: 'D:\\USB\\whisper-small',
        file_count: 4,
        total_bytes: 500_000_000,
        warnings: ['检测到其他规格的 Whisper 模型（非原版 sbintuitions/kana-whisper），仍允许导入使用，但日语假名直出准确率可能有所差异。'],
        error: null,
      }),
      'POST /api/asr/local/import': () => {
        presetDownloaded = true;
        return {
          id: 'jimp',
          kind: 'asr-import',
          project_id: null,
          status: 'succeeded',
          progress: 1.0,
          message: '本地模型导入完成',
          error: null,
          created: 'z',
          finished: 'z2',
          output: { preset: 'kana-whisper', mode: 'copy', warnings: ['检测到其他规格的 Whisper 模型'] },
        };
      },
    });

    renderUI(<AudioReadingsDialog projectId="p4" onClose={() => undefined} />);
    await userEvent.selectOptions(await screen.findByRole('combobox', { name: '语音识别模型' }), 'kana-whisper');
    await userEvent.selectOptions(await screen.findByRole('combobox', { name: '模型下载源' }), 'hf-mirror');
    await userEvent.click(screen.getByRole('button', { name: '下载模型' }));

    await waitFor(() => expect(api.find('POST', '/api/asr/download')).toHaveLength(1));
    expect(api.find('POST', '/api/asr/download')[0].body).toMatchObject({ preset: 'kana-whisper', source: 'hf-mirror' });
    expect(await screen.findByText('模型下载失败')).toBeInTheDocument();
    expect(screen.getByText(/C:\\MiliKara\\models\\asr\\kana-whisper/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: /选择本地模型文件夹/ }));
    expect(await screen.findByText('模型校验通过')).toBeInTheDocument();
    expect(screen.getByText(/检测到其他规格的 Whisper 模型/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: '确认导入' }));
    await waitFor(() => expect(api.find('POST', '/api/asr/local/import')).toHaveLength(1));
    expect(api.find('POST', '/api/asr/local/import')[0].body).toMatchObject({
      preset: 'kana-whisper',
      path: 'D:\\USB\\whisper-small',
      mode: 'copy',
    });
    expect(await screen.findByText('已离线就绪')).toBeInTheDocument();
  });

  it('retries transient poll errors, re-attaches to live jobs on remount, and guards stale inspect races', async () => {
    seed();
    let getJobCalls = 0;
    let resolveSlowInspect!: (v: unknown) => void;
    const slowInspectPromise = new Promise((res) => { resolveSlowInspect = res; });

    mockApi({
      'GET /api/asr/presets': () => PRESETS,
      'GET /api/asr/jobs': () => [{
        id: 'jdl_live',
        kind: 'asr-download',
        project_id: null,
        status: 'running',
        progress: 0.4,
        message: '正在从 HF-Mirror 下载…',
        error: null,
        created: 'z',
        finished: null,
        output: null,
        meta: { preset: 'kana-whisper' },
      }],
      'GET /api/jobs/jdl_live': () => {
        getJobCalls += 1;
        if (getJobCalls === 1) throw new Error('temporary network blip');
        return {
          id: 'jdl_live',
          kind: 'asr-download',
          project_id: null,
          status: 'succeeded',
          progress: 1.0,
          message: '下载完成',
          error: null,
          created: 'z',
          finished: 'z2',
          output: { preset: 'kana-whisper', downloaded: true },
          meta: { preset: 'kana-whisper' },
        };
      },
      'POST /api/asr/local/inspect': (c) => {
        if (c.body?.preset === 'kana-whisper') return slowInspectPromise;
        return {
          valid: true,
          preset: c.body?.preset,
          detected_preset: c.body?.preset,
          resolved_path: c.body?.path,
          file_count: 3,
          total_bytes: 1000,
          warnings: [],
          error: null,
        };
      },
    });

    const view1 = renderUI(<AudioReadingsDialog projectId="p_race" onClose={() => undefined} />);
    await userEvent.selectOptions(await screen.findByRole('combobox', { name: '语音识别模型' }), 'kana-whisper');

    // Re-attached live download should finish after transient poll error retry (toast shown)
    expect(await screen.findByText(/正在从 HF-Mirror 下载/)).toBeInTheDocument();
    await waitFor(() => expect(getJobCalls).toBeGreaterThanOrEqual(2), { timeout: 3000 });
    await waitFor(() => expect(useApp.getState().toasts.some((t) => t.title.includes('已下载'))).toBe(true), { timeout: 3000 });

    // Trigger slow inspect on kana-whisper, then edit path -> clears inspect, and switch preset -> ignores stale kana-whisper response
    await userEvent.click(screen.getByRole('button', { name: /选择本地文件夹导入/ }));
    const pathInput = screen.getByLabelText('本地模型文件夹路径');
    await userEvent.type(pathInput, '/tmp/kana-dir');
    await userEvent.click(screen.getByRole('button', { name: '校验目录' }));

    // Edit path immediately clears / invalidates stale inspect result & switches preset
    await userEvent.selectOptions(screen.getByRole('combobox', { name: '语音识别模型' }), 'qwen3-asr');
    resolveSlowInspect({
      valid: true,
      preset: 'kana-whisper',
      detected_preset: 'kana-whisper',
      resolved_path: '/tmp/kana-dir',
      file_count: 5,
      total_bytes: 100,
      warnings: [],
      error: null,
    });
    await new Promise((r) => setTimeout(r, 40));
    expect(screen.queryByText('模型校验通过')).not.toBeInTheDocument();

    // Now inspect valid path on qwen3-asr, then edit path -> result disappears
    await userEvent.clear(screen.getByLabelText('本地模型文件夹路径'));
    await userEvent.type(screen.getByLabelText('本地模型文件夹路径'), '/tmp/q3-dir');
    await userEvent.click(screen.getByRole('button', { name: '校验目录' }));
    expect(await screen.findByText('模型校验通过')).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText('本地模型文件夹路径'), '-edited');
    expect(screen.queryByText('模型校验通过')).not.toBeInTheDocument();
    view1.unmount();

    // SimpleSettings source change sends partial patch without overwriting asr_local_paths
    const settingsWithPreset = structuredClone(SETTINGS);
    settingsWithPreset.simple.asr_preset = 'kana-whisper';
    seed(settingsWithPreset);
    const api2 = mockApi({
      'GET /api/asr/presets': () => PRESETS,
      'GET /api/asr/jobs': () => [],
      'PUT /api/settings': () => settingsWithPreset,
    });
    renderUI(<SimpleSettings />);
    await userEvent.selectOptions(await screen.findByRole('combobox', { name: '模型下载源' }), 'hf-mirror');
    await waitFor(() => expect(api2.find('PUT', '/api/settings')).toHaveLength(1));
    expect(api2.find('PUT', '/api/settings')[0].body.simple).toEqual({ asr_download_source: 'hf-mirror' });
  });
});
