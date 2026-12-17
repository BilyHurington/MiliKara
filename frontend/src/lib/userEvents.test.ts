import { afterEach, describe, expect, it, vi } from 'vitest';
import { installUserEventLogging } from './userEvents';

const flushMicro = () => new Promise((r) => setTimeout(r, 10));

describe('user event logging', () => {
  let dispose: (() => void) | null = null;

  afterEach(() => {
    dispose?.();
    dispose = null;
    document.body.innerHTML = '';
    vi.unstubAllGlobals();
  });

  it('records button clicks with their dialog or page context', async () => {
    const fetchMock = vi.fn(async () => new Response('{"ok":true}', { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);
    document.body.innerHTML = `
      <main><h1>人工检查</h1><button id="save">保存修改</button></main>
      <div role="dialog" aria-label="运行日志">
        <button id="close" aria-label="关闭运行日志（Esc）"></button>
      </div>`;
    dispose = installUserEventLogging(document, 0);

    (document.getElementById('save') as HTMLElement).click();
    (document.getElementById('close') as HTMLElement).click();
    await flushMicro();

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const call = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(call[0]).toBe('/api/logs/events');
    const events = JSON.parse(String(call[1].body)).events;
    expect(events).toEqual([
      { action: '点击', label: '保存修改', context: '页面：人工检查' },
      { action: '点击', label: '关闭运行日志（Esc）', context: '对话框：运行日志' },
    ]);
  });

  it('records choices and checkbox changes, but never text typed into inputs', async () => {
    const fetchMock = vi.fn(async () => new Response('{"ok":true}', { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);
    document.body.innerHTML = `
      <label>语音识别模型
        <select id="model" aria-label="语音识别模型">
          <option value="a">模型 A</option>
          <option value="b" selected>模型 B</option>
        </select>
      </label>
      <label><input id="cb" type="checkbox" aria-label="显示翻译">显示翻译</label>
      <label>歌词<input id="lyrics" type="text"></label>`;
    dispose = installUserEventLogging(document, 0);

    const select = document.getElementById('model') as HTMLSelectElement;
    select.value = 'a';
    select.dispatchEvent(new Event('change', { bubbles: true }));
    const cb = document.getElementById('cb') as HTMLInputElement;
    cb.checked = true;
    cb.dispatchEvent(new Event('change', { bubbles: true }));
    const lyrics = document.getElementById('lyrics') as HTMLInputElement;
    lyrics.value = 'secret lyrics';
    lyrics.dispatchEvent(new Event('change', { bubbles: true }));
    await flushMicro();

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const call = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    const events = JSON.parse(String(call[1].body)).events;
    expect(events).toEqual([
      { action: '选择', label: '语音识别模型 → 模型 A', context: '' },
      { action: '勾选', label: '显示翻译', context: '' },
    ]);
    expect(JSON.stringify(events)).not.toContain('secret lyrics');
  });

  it('mentions the radio group and stops sending after uninstall', async () => {
    const fetchMock = vi.fn(async () => new Response('{"ok":true}', { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);
    document.body.innerHTML = `
      <div role="radiogroup" aria-label="识别范围">
        <button role="radio">全部行</button>
        <button role="radio">仅待确认</button>
      </div>`;
    dispose = installUserEventLogging(document, 0);

    (document.querySelectorAll('[role="radio"]')[1] as HTMLElement).click();
    await flushMicro();
    const call = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(JSON.parse(String(call[1].body)).events[0]).toEqual({
      action: '点击', label: '仅待确认', context: '识别范围',
    });

    dispose();
    dispose = null;
    (document.querySelectorAll('[role="radio"]')[0] as HTMLElement).click();
    await flushMicro();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
