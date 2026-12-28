// AI reading settings (shared by the settings page and the AI tab): on / off, then how the prompt
// gets to an AI — by hand through any web chat, Claude Code / Codex CLI, or an OpenAI-compatible API.
// Saved immediately.

import { Bot, CheckCircle2, KeyRound, MessagesSquare, PlugZap, RefreshCw, TerminalSquare, XCircle } from 'lucide-react';
import { useEffect, useState, type ReactNode } from 'react';
import { api } from '@/lib/api';
import { cn } from '@/lib/format';
import { isEnter } from '@/lib/keys';
import type { AiProviderId, AiProviderInfo, AppSettings, CliChoice } from '@/lib/types';
import { run, toast } from '@/store/app';
import { loadProviders, saveSettings, settingsSaved, useSimple } from '@/store/simple';
import { arrowNav, Badge, Button, Field, Input, Select, Switch } from '@/components/ui';

const CHOICES: { id: AiProviderId; label: string; hint: string; icon: ReactNode }[] = [
  { id: 'manual', label: '手动（网页聊天）', hint: '复制提示词到任意 AI 聊天网页，再粘贴回复；不用安装，也不用 API Key', icon: <MessagesSquare className="size-4" /> },
  { id: 'claude', label: 'Claude Code', hint: '本机、桌面应用自带或 WSL 里的 claude（需已登录）', icon: <TerminalSquare className="size-4" /> },
  { id: 'codex', label: 'Codex', hint: '本机、桌面应用自带或 WSL 里的 codex（需已登录）', icon: <TerminalSquare className="size-4" /> },
  { id: 'openai', label: 'OpenAI 兼容 API', hint: '任意 /chat/completions 接口', icon: <PlugZap className="size-4" /> },
];

export function AiSettingsForm({ compact }: { compact?: boolean }) {
  const settings = useSimple((s) => s.settings);
  const providers = useSimple((s) => s.providers);
  const [test, setTest] = useState<{ ok: boolean; text: string } | null>(null);
  const [testing, setTesting] = useState(false);

  useEffect(() => {
    if (!providers) void run(() => loadProviders(), '检测 AI 工具失败');
  }, [providers]);

  if (!settings) return null;
  const ai = settings.ai;
  const save = (patch: Partial<AppSettings['ai']> & { api_key?: string; clear_api_key?: boolean }) =>
    run(async () => { await saveSettings({ ai: patch }); setTest(null); }, '保存设置失败');
  const avail = (id: AiProviderId) => (id === 'manual' || id === 'openai' ? null : providers?.find((p) => p.id === id));

  const runTest = () => run(async () => {
    setTesting(true);
    try {
      // a field edited just before (its save starts on blur, i.e. with this click) must be saved first:
      // the server tests the saved settings
      (document.activeElement as HTMLElement | null)?.blur?.();
      await settingsSaved();
      const r = await api.post<{ ok: boolean; reply?: string; error?: string; model?: string; elapsed_s?: number; cost_usd?: number | null }>('/api/ai/test', {});
      setTest(r.ok
        ? { ok: true, text: `回复「${r.reply}」 · ${r.elapsed_s} 秒${r.model ? ` · ${r.model}` : ''}${r.cost_usd != null ? ` · $${r.cost_usd.toFixed(4)}` : ''}` }
        : { ok: false, text: r.error ?? '失败' });
    } finally {
      setTesting(false);
    }
  }, '测试失败');

  return (
    <div className="space-y-4">
      <Switch checked={ai.enabled} onChange={(v) => void save({ enabled: v })} label="使用 AI 注音" />
      {!ai.enabled && (
        <p className="flex items-start gap-1.5 text-xs text-muted">
          <XCircle className="mt-0.5 size-3.5 shrink-0" />
          关闭时只用规则读音（详细模式“读音”页仍可随时手动网页聊天往返）。
        </p>
      )}
      {ai.enabled && <>
      <div role="radiogroup" aria-label="AI 提供方" onKeyDown={(e) => arrowNav(e)} className={cn('grid gap-2', compact ? 'sm:grid-cols-4' : 'sm:grid-cols-2')}>
        {CHOICES.map((c) => {
          const on = ai.provider === c.id;
          const info = avail(c.id);
          return (
            <button key={c.id} type="button" role="radio" aria-checked={on} tabIndex={on ? 0 : -1} onClick={() => { if (!on) void save({ provider: c.id }); }}
              className={cn('focus-ring flex items-start gap-2.5 rounded-xl border px-3 py-2.5 text-left transition',
                on ? 'border-accent bg-accent-soft/60 ring-1 ring-accent' : 'border-line hover:border-line-strong hover:bg-surface-2')}>
              <span className={cn('mt-0.5', on ? 'text-accent' : 'text-muted')}>{c.icon}</span>
              <span className="min-w-0">
                <span className="flex flex-wrap items-center gap-1.5 text-[13px] font-semibold">
                  {c.label}
                  {info && <Badge tone={info.available ? 'ok' : 'warn'}>{info.available ? '已安装' : '未找到'}</Badge>}
                </span>
                {!compact && <span className="mt-0.5 block text-xs text-muted">{info?.available && info.version ? info.version : c.hint}</span>}
              </span>
            </button>
          );
        })}
      </div>

      {ai.provider === 'manual' && (
        <p className="text-xs text-muted">
          极简模式：添加任务后会弹出提示词，复制到 AI 聊天网页发送，再把回复粘贴回来，任务就继续自动完成（也可以跳过）。
          详细模式：在“读音”页用“复制提示词 → 粘贴回复”。
        </p>
      )}
      <Field label="语言・方言提示（可选）"
        hint="写进 AI 注音的提示词，优先于内置规则。例如：这首歌是琉球语（うちなーぐち），汉字请按琉球语读法注音（愛す＝ちゅらさぬ 等）">
        <Input defaultValue={ai.lang_hint} key={`h-${ai.lang_hint}`} aria-label="语言・方言提示"
          placeholder="例：歌词为琉球语，请按琉球语发音注音"
          onBlur={(e) => e.target.value !== ai.lang_hint && save({ lang_hint: e.target.value.trim() })} />
      </Field>
      {ai.provider !== 'manual' && (
        <div className="space-y-3">
          {ai.provider === 'openai' ? (
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="接口地址（Base URL）">
                <Input defaultValue={ai.base_url} key={`u-${ai.base_url}`} placeholder="https://api.openai.com/v1"
                  onBlur={(e) => e.target.value !== ai.base_url && save({ base_url: e.target.value.trim() })} />
              </Field>
              <Field label="模型">
                <Input defaultValue={ai.model} key={`m-${ai.model}`} placeholder="例如 gpt-4.1-mini"
                  onBlur={(e) => e.target.value !== ai.model && save({ model: e.target.value.trim() })} />
              </Field>
              <Field label={<span className="flex items-center gap-1.5"><KeyRound className="size-3.5" />API Key</span>}
                hint={ai.has_api_key ? '已保存在本机（不会写进项目或导出包）' : ai.env_key_present ? `未保存；将使用环境变量 ${ai.api_key_env}` : `可留空并设置环境变量 ${ai.api_key_env}`}>
                <div className="flex gap-2">
                  <Input type="password" autoComplete="off" placeholder={ai.has_api_key ? '••••••••（已保存）' : 'sk-…'}
                    aria-label="API Key"
                    onKeyDown={(e) => { if (isEnter(e)) (e.target as HTMLInputElement).blur(); }}
                    onBlur={(e) => {
                      const input = e.target;
                      const v = input.value.trim();
                      if (!v) return;
                      void run(async () => {
                        await saveSettings({ ai: { api_key: v } });
                        input.value = '';
                        setTest(null);
                        toast('ok', '已保存 API Key');  // only once the server has it
                      }, '保存 API Key 失败');
                    }} />
                  {ai.has_api_key && <Button variant="ghost" size="sm" onClick={() => save({ clear_api_key: true })}>清除</Button>}
                </div>
              </Field>
              <Field label="环境变量名" hint="没有保存 Key 时从这个环境变量读取">
                <Input defaultValue={ai.api_key_env} key={`e-${ai.api_key_env}`}
                  onBlur={(e) => e.target.value !== ai.api_key_env && save({ api_key_env: e.target.value.trim() || 'OPENAI_API_KEY' })} />
              </Field>
            </div>
          ) : (
            <>
              <CliWhere provider={ai.provider} choice={(ai.provider === 'claude' ? ai.claude_cli : ai.codex_cli) ?? { where: 'auto', path: '' }}
                info={avail(ai.provider) ?? null}
                onChange={(c) => save({ [`${ai.provider}_cli`]: c } as Partial<AppSettings['ai']>).then(() => loadProviders(true))} />
              <Field label="模型（可选）" hint={ai.provider === 'claude' ? '留空使用 Claude Code 的默认模型；例如 sonnet、haiku 更便宜' : '留空使用 Codex 的默认模型'}>
                <Input defaultValue={ai.model} key={`m-${ai.provider}-${ai.model}`} placeholder="留空使用默认"
                  onBlur={(e) => e.target.value !== ai.model && save({ model: e.target.value.trim() })} />
              </Field>
            </>
          )}
          <div className="flex flex-wrap items-center gap-3">
            <Button size="sm" variant="secondary" icon={<Bot className="size-4" />} loading={testing} onClick={runTest}>测试连接</Button>
            {ai.provider !== 'openai' && (
              <Button size="sm" variant="ghost" icon={<RefreshCw className="size-3.5" />} onClick={() => run(() => loadProviders(true))}>重新检测</Button>
            )}
            {test && (
              <span className={cn('flex items-center gap-1.5 text-xs', test.ok ? 'text-ok' : 'text-danger')}>
                {test.ok ? <CheckCircle2 className="size-4" /> : <XCircle className="size-4" />}{test.text}
              </span>
            )}
          </div>
          <p className="text-xs text-subtle">
            使用 AI 时，歌词会发送给所选的服务（和网页聊天一样），音频不会发送。命令行工具在一个空的临时目录中运行，并被要求只回答注音；
            它们仍以你的账号运行（Codex 的只读沙箱也能读取本机文件），介意的话请改用 API 或网页聊天往返。
          </p>
        </div>
      )}
      </>}
    </div>
  );
}

/** Which copy of Claude Code / Codex runs: found automatically (PATH, then a desktop app's own copy,
 *  then WSL), one of the places it was found, or a program path typed by hand. */
function CliWhere({ provider, choice, info, onChange }: {
  provider: 'claude' | 'codex' | 'openai' | 'manual'; choice: CliChoice; info: AiProviderInfo | null;
  onChange: (c: CliChoice) => void;
}) {
  const name = provider === 'claude' ? 'claude' : 'codex';
  const found = info?.locations ?? [];
  const chosen = info?.chosen ?? null;
  const options = [...found.filter((l) => l.source !== 'custom')];
  // a choice made earlier but not found now stays listed
  const known = choice.where === 'auto' || choice.where === 'custom' || options.some((l) => l.where === choice.where);
  return (
    <div className="space-y-2">
      <Field label="运行位置" hint={info == null ? '检测中…' : chosen
        ? `正在使用：${chosen.label}${chosen.version ? ` · ${chosen.version}` : ''} · ${chosen.program}`
        : info.detail}>
        <Select aria-label="运行位置" value={choice.where} onChange={(e) => onChange({ ...choice, where: e.target.value })}>
          <option value="auto">自动（命令行 → 桌面应用自带 → WSL）</option>
          {options.map((l) => (
            <option key={l.where} value={l.where}>{l.label}{l.version ? ` · ${l.version}` : ''}</option>
          ))}
          {!known && <option value={choice.where}>{choice.where.startsWith('wsl:') ? `WSL（${choice.where.slice(4) || '默认'}）` : choice.where}（现在没有找到）</option>}
          <option value="custom">自定义路径…</option>
        </Select>
      </Field>
      {choice.where === 'custom' && (
        <Field label="程序路径" hint={`${name} 程序的完整路径；Windows 上以 / 开头的路径会在 WSL 里运行（例如 /home/你/.nvm/versions/node/v22/bin/${name}）`}>
          <Input defaultValue={choice.path} key={`p-${provider}-${choice.path}`} placeholder={provider === 'claude' ? '例如 C:\\Users\\你\\.local\\bin\\claude.exe' : '例如 /usr/local/bin/codex'}
            aria-label="程序路径" onKeyDown={(e) => { if (isEnter(e)) (e.target as HTMLInputElement).blur(); }}
            onBlur={(e) => e.target.value.trim() !== choice.path && onChange({ ...choice, path: e.target.value.trim() })} />
        </Field>
      )}
    </div>
  );
}
