import { useLayoutEffect, useRef } from 'react';

/** Where the person is writing: the line of the caret in a text box, or else the whole focused control. */
function writingAt(): { bottom: number } | null {
  const el = document.activeElement;
  if (!el || el === document.body) return null;
  const box = el.getBoundingClientRect();
  if (!(el instanceof HTMLTextAreaElement)) return box;
  // A text box does not tell where its caret is, so the text before the caret is laid out once more the same way.
  const style = getComputedStyle(el);
  const copy = document.createElement('div');
  for (const name of ['font', 'letterSpacing', 'lineHeight', 'tabSize', 'padding', 'overflowWrap', 'wordBreak'] as const) copy.style[name] = style[name];
  copy.style.whiteSpace = el.wrap === 'off' ? 'pre' : 'pre-wrap';
  Object.assign(copy.style, { position: 'absolute', top: '0', visibility: 'hidden', boxSizing: 'border-box', width: `${el.clientWidth}px` });
  copy.textContent = el.value.slice(0, el.selectionEnd);
  const caret = copy.appendChild(document.createElement('span'));
  caret.textContent = '\u200b';
  caret.style.display = 'inline-block'; // as tall as its whole line
  document.body.append(copy);
  const end = caret.getBoundingClientRect().bottom - copy.getBoundingClientRect().top;
  copy.remove();
  return { bottom: Math.min(box.bottom, box.top + el.clientTop + end - el.scrollTop) };
}

/**
 * Said once, one minute before the login ends. It stays at the top of the window however far the page is scrolled and
 * takes its height away from the page: everything else that sticks or floats starts below `--expiry-bar`.
 * It is drawn at one place for the portal and the Web Desktop, so that changing between them does not say it again.
 */
export function ExpiryWarning() {
  const bar = useRef<HTMLParagraphElement>(null);
  useLayoutEffect(() => {
    const root = document.documentElement;
    const measure = () => root.style.setProperty('--expiry-bar', `${Math.ceil(bar.current!.getBoundingClientRect().height)}px`);
    // The page moves down by the height of the bar; the browser would otherwise scroll that away and leave its top covered.
    root.style.overflowAnchor = 'none';
    measure();
    const height = bar.current!.offsetHeight;
    for (let el = document.activeElement?.parentElement; el; el = el.parentElement) {
      const scrolls = el === root || /auto|scroll/.test(getComputedStyle(el).overflowY);
      const end = el === root ? root.clientHeight : el.getBoundingClientRect().bottom;
      const below = scrolls ? (writingAt()?.bottom ?? 0) - end : 0;
      // What could be seen before the bar came is at most one height further down now, give or take a cut line.
      if (below > 0 && below < height + 8) el.scrollBy({ top: Math.ceil(below), behavior: 'instant' });
    }
    const settled = setTimeout(() => { root.style.overflowAnchor = ''; }, 100);
    window.addEventListener('resize', measure);
    return () => {
      clearTimeout(settled);
      window.removeEventListener('resize', measure);
      root.style.overflowAnchor = '';
      root.style.removeProperty('--expiry-bar');
    };
  }, []);
  return (
    <p ref={bar} role="alert" className="expiry-warning" data-testid="session-expiring">
      로그인이 1분 안에 끝납니다. 편집을 저장하세요. 만료 뒤에는 이 탭에서 같은 계정으로 다시 로그인하세요.
    </p>
  );
}
