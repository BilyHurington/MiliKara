import { fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { mockApi, renderUI, seedStore } from '@/test/helpers';
import { Topbar } from './Topbar';

const emptyLog = { lines: [], next: 0, earliest: 0, missed: false };

describe('Log → 终端日志', () => {
  it('shows the console lines the service terminal shows, then only new ones', async () => {
    seedStore('input');
    let since: string | null = null;
    mockApi({
      'GET /api/logs': (call) => {
        since = new URL(call.url, 'http://x').searchParams.get('since');
        if (since === null) {
          return { lines: [{ n: 1, text: '23:50:01 [对齐] 开始 job_1' }, { n: 2, text: 'Traceback (most recent call last):' }],
            next: 2, earliest: 1, missed: false };
        }
        return { lines: [], next: Number(since), earliest: 1, missed: false };
      },
    });
    renderUI(<Topbar />);
    fireEvent.click(screen.getByRole('button', { name: '运行日志与进度' }));
    fireEvent.click(await screen.findByRole('radio', { name: '终端日志' }));

    await waitFor(() => expect(screen.getByText(/\[对齐\] 开始 job_1/)).toBeInTheDocument());
    expect(screen.getByText('Traceback (most recent call last):')).toBeInTheDocument();
    expect(since).toBeNull();  // the first read takes the newest lines
    await waitFor(() => expect(since).toBe('2'), { timeout: 3000 });  // then the poll asks for newer ones
  });

  it('floats: the window is dragged by its title bar and resized from the corner', async () => {
    seedStore('input');
    mockApi({ 'GET /api/logs': () => emptyLog });
    renderUI(<Topbar />);
    fireEvent.click(screen.getByRole('button', { name: '运行日志与进度' }));
    const dialog = await screen.findByRole('dialog', { name: '运行日志' });
    const header = dialog.firstElementChild as HTMLElement;
    const handle = dialog.lastElementChild as HTMLElement;
    const left = parseFloat(dialog.style.left);
    const top = parseFloat(dialog.style.top);

    fireEvent.pointerDown(header, { pointerId: 1, button: 0, clientX: 900, clientY: 100 });
    fireEvent.pointerMove(header, { pointerId: 1, clientX: 700, clientY: 260 });
    fireEvent.pointerUp(header, { pointerId: 1 });
    expect(parseFloat(dialog.style.left)).toBe(left - 200);
    expect(parseFloat(dialog.style.top)).toBe(top + 160);

    const width = parseFloat(dialog.style.width);
    fireEvent.pointerDown(handle, { pointerId: 2, button: 0, clientX: 100, clientY: 100 });
    fireEvent.pointerMove(handle, { pointerId: 2, clientX: parseFloat(dialog.style.left) + width + 120, clientY: 900 });
    fireEvent.pointerUp(handle, { pointerId: 2 });
    expect(parseFloat(dialog.style.width)).toBeGreaterThan(width);

    // Esc closes it
    fireEvent.keyDown(window, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '运行日志' })).not.toBeInTheDocument());
  });
});
