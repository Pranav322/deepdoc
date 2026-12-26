'use client';

import { useEffect } from 'react';
import { usePathname } from 'next/navigation';

/** Give every code block on a page a copy button. The page itself is static HTML. */
export default function CodeCopy() {
  const pathname = usePathname();

  useEffect(() => {
    const added: HTMLElement[] = [];
    for (const pre of document.querySelectorAll<HTMLElement>('.dd-prose pre')) {
      if (pre.parentElement?.classList.contains('dd-code')) continue;
      // Beside the block and not in it, so it stays put when the code scrolls.
      const frame = document.createElement('div');
      frame.className = 'dd-code';
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'dd-copy';
      button.textContent = 'Copy';
      button.setAttribute('aria-label', 'Copy code');
      button.addEventListener('click', async () => {
        try {
          await navigator.clipboard.writeText(pre.textContent?.trimEnd() ?? '');
          button.textContent = 'Copied';
        } catch {
          button.textContent = 'Not copied';
        }
        setTimeout(() => { button.textContent = 'Copy'; }, 1500);
      });
      pre.replaceWith(frame);
      frame.append(pre, button);
      added.push(frame);
    }
    return () => {
      for (const frame of added) {
        const pre = frame.querySelector('pre');
        if (pre && frame.isConnected) frame.replaceWith(pre);
      }
    };
  }, [pathname]);

  return null;
}
