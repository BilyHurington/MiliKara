// NCM (NetEase Cloud Music) conversion: drop a .ncm file, decrypt it and save
// it again as mp3 / wav / flac / m4a / wma — optionally as the project's 原曲.

import { Download, FileMusic, Music2 } from 'lucide-react';
import { useState } from 'react';
import { Button, DropZone, Field, Select } from '@/components/ui';
import { convertNcm } from '@/lib/api';
import { fmtBytes, fmtMs } from '@/lib/format';
import { run, toast } from '@/store/app';

const FORMATS: [string, string][] = [
  ['mp3', 'MP3'], ['wav', 'WAV'], ['flac', 'FLAC'], ['m4a', 'M4A（AAC）'], ['wma', 'WMA'],
];
const LOSSY = new Set(['mp3', 'm4a', 'wma']);
const BITRATES = ['96', '128', '160', '192', '256', '320'];
const SAMPLE_RATES: [string, string][] = [
  ['original', '与原文件相同'], ['22050', '22050 Hz'], ['32000', '32000 Hz'], ['44100', '44100 Hz'], ['48000', '48000 Hz'],
];
const CHANNELS: [string, string][] = [['original', '与原文件相同'], ['1', '单声道'], ['2', '立体声']];

interface Converted {
  blob: Blob | null;  // null when the server saved the file into `saveDir`
  filename: string;
  path: string | null;
  durationMs: number | null;
  sampleRate: number | null;
  channels: number | null;
}

export function NcmConvertCard({ onUseOriginal, saveDir }: { onUseOriginal?: (file: File) => void; saveDir?: string }) {
  const [file, setFile] = useState<File | null>(null);
  const [format, setFormat] = useState('mp3');
  const [bitrate, setBitrate] = useState('320');
  const [sampleRate, setSampleRate] = useState('original');
  const [channels, setChannels] = useState('original');
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Converted | null>(null);
  const lossy = LOSSY.has(format);
  // a lossless target ignores the bitrate: the stored one is kept for going back to a lossy format
  const target = lossy ? ` · ${bitrate} kbps` : ' · 无损';

  const pick = (f: File) => {
    if (!f.name.toLowerCase().endsWith('.ncm')) {
      toast('error', '不是 NCM 文件', `${f.name}：请选择网易云音乐下载的 .ncm 文件`);
      return;
    }
    setFile(f);
    setResult(null);
  };

  const convert = () => run(async () => {
    if (!file) return;
    setBusy(true);
    try {
      const r = await convertNcm(file, {
        format, bitrate: lossy ? bitrate : '', sampleRate, channels,
        dir: saveDir, save: saveDir !== undefined,
      });
      setResult(r);
      toast('ok', '转换完成', r.path ? `${r.filename} · 已保存` : r.filename);
    } finally {
      setBusy(false);
    }
  }, 'NCM 转换失败');

  const download = () => {
    if (!result?.blob) return;
    const href = URL.createObjectURL(result.blob);
    const a = document.createElement('a');
    a.href = href;
    a.download = result.filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(href), 60_000);
  };

  return (
    <div className="rounded-xl border border-line bg-surface-2/40 p-4">
      <div className="flex items-start gap-3">
        <div className="grid size-10 shrink-0 place-items-center rounded-xl bg-accent-soft text-accent">
          <FileMusic className="size-5" />
        </div>
        <div className="min-w-0 flex-1">
          <div className="text-[13px] font-semibold">NCM 转换</div>
          <div className="mt-0.5 text-xs text-muted">
            网易云音乐下载的 .ncm 转为常用音频{target}；{saveDir ? '转换后保存到上面设置的文件夹。' : '转换后可下载，或直接设为原曲。'}
          </div>
        </div>
      </div>

      <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Field label="格式">
          <Select value={format} onChange={(e) => setFormat(e.target.value)} aria-label="输出格式">
            {FORMATS.map(([v, label]) => <option key={v} value={v}>{label}</option>)}
          </Select>
        </Field>
        <Field label="比特率" hint={lossy ? undefined : 'WAV / FLAC 是无损格式，不需要比特率'}>
          <Select value={lossy ? bitrate : ''} disabled={!lossy} onChange={(e) => setBitrate(e.target.value)} aria-label="比特率">
            {lossy
              ? BITRATES.map((v) => <option key={v} value={v}>{v} kbps</option>)
              : <option value="">无损</option>}
          </Select>
        </Field>
        <Field label="采样率">
          <Select value={sampleRate} onChange={(e) => setSampleRate(e.target.value)} aria-label="采样率">
            {SAMPLE_RATES.map(([v, label]) => <option key={v} value={v}>{label}</option>)}
          </Select>
        </Field>
        <Field label="声道">
          <Select value={channels} onChange={(e) => setChannels(e.target.value)} aria-label="声道">
            {CHANNELS.map(([v, label]) => <option key={v} value={v}>{label}</option>)}
          </Select>
        </Field>
      </div>

      <div className="mt-3 flex flex-wrap items-center gap-3">
        <div className="min-w-0 flex-1">
          <DropZone
            accept=".ncm"
            onFile={pick}
            compact
            busy={busy}
            disabled={busy}
            title={file ? file.name : '拖入或点击选择 .ncm 文件'}
            hint={file ? `${fmtBytes(file.size)} · 转换会按上面的选项重新编码` : '网易云音乐下载的文件；封面和歌曲信息不会被带过去'}
          />
        </div>
        <Button onClick={convert} disabled={!file || busy} aria-label="转换 NCM">
          {busy ? '转换中…' : '开始转换'}
        </Button>
      </div>

      {result && (
        <div className="mt-3 rounded-lg border border-line bg-surface px-3 py-2.5">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
            <span className="min-w-0 truncate font-medium" title={result.filename}>{result.filename}</span>
            {result.blob && <span className="tabular text-muted">{fmtBytes(result.blob.size)}</span>}
            {result.durationMs != null && <span className="tabular text-muted">{fmtMs(result.durationMs)}</span>}
            {result.sampleRate != null && <span className="tabular text-muted">{result.sampleRate} Hz</span>}
            {result.channels != null && <span className="text-muted">{result.channels === 1 ? '单声道' : result.channels === 2 ? '立体声' : `${result.channels} 声道`}</span>}
          </div>
          {result.path && <div className="mt-1 text-xs break-all text-muted" title={result.path}>已保存到 {result.path}</div>}
          {result.blob && (
            <div className="mt-2 flex flex-wrap gap-2">
              <Button size="sm" variant="secondary" icon={<Download className="size-3.5" />} onClick={download}>
                下载
              </Button>
              {onUseOriginal && (
                <Button
                  size="sm"
                  icon={<Music2 className="size-3.5" />}
                  onClick={() => onUseOriginal(new File([result.blob!], result.filename, { type: result.blob!.type }))}
                >
                  设为原曲
                </Button>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
