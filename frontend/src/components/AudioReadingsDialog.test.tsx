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

  it('AudioReadingsDialog works standalone in Detailed Mode without reexport', async () => {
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
            lines: { L1: { start_ms: 0, end_ms: 1000, heard_kana: '', anchor_quality: 1.0, confidence: 'high', segments: [{ seg_index: 0, surface: '明日', old_reading: 'あした', new_reading: 'あす', heard_reading: 'あす', match_kind: 'mms_dict', confidence: 'high', old_score: -3.0, new_score: -0.5, delta_score: 2.5, katakana: false }] } },
          },
        },
      }),
    });

    let closed = false;
    renderUI(<AudioReadingsDialog projectId="p2" onClose={() => { closed = true; }} />);
    const sel = await screen.findByRole('combobox', { name: '语音识别模型' });
    await userEvent.selectOptions(sel, 'mms-dict');
    await userEvent.click(screen.getByRole('button', { name: /开始听音识别/ }));
    expect(await screen.findByText('あす')).toBeInTheDocument();
    expect(screen.getByText('词典优选')).toBeInTheDocument();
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
    expect(screen.queryByText('声学未通过')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /应用所选 1 行/ })).toBeInTheDocument();

    const expandBtn = screen.getByRole('button', { name: /查看声学未通过的识别项/ });
    expect(expandBtn).toHaveAttribute('aria-expanded', 'false');
    await userEvent.click(expandBtn);

    expect(screen.getByRole('button', { name: /收起声学未通过的识别项/ })).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('ひかりん')).toBeInTheDocument();
    expect(screen.getAllByText('そらあ').length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText('空へ')).toBeInTheDocument();
    expect(screen.getAllByText('声学未通过')).toHaveLength(2);
    expect(screen.getByRole('button', { name: /应用所选 1 行/ })).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: /收起声学未通过的识别项/ }));
    expect(screen.queryByText('ひかりん')).not.toBeInTheDocument();
    expect(screen.queryByText('そらあ')).not.toBeInTheDocument();
    expect(screen.queryByText('空へ')).not.toBeInTheDocument();
    expect(screen.queryByText('声学未通过')).not.toBeInTheDocument();
  });
});
