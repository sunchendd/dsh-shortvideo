/**
 * Browser half of the board bundle: ONE read-only sidebar entry.
 *
 *   视频看板 → /boardview/app/board.html
 *
 * 看板页是 ui/board.html（零构建、纯 GET、5s 轮询）。Host 侧保证后端可达
 * （兜底以 SV_VIEWER=1 只读拉起），这里只做：探测 → iframe / 空态提示。
 * iframe 与主插件同款 sandbox：不放 allow-popups / allow-top-navigation，
 * 页面里任何跳转都不能把 Harness 窗口带走。
 */
window.__ModuleLoader__.load({
  id: '@local/dsh-board',
  factory(require) {
    const React = require('react');
    const h = React.createElement;
    const { useEffect, useState } = React;

    /** Sidebar panel id + mount. One entry, one namespace. */
    const BOARD = { ns: 'svboard', id: 'svboard', mount: '/boardview', page: '/app/board.html', order: 23 };
    const zh = {
      board: { panel: '视频看板' },
    };
    const en = {
      board: { panel: 'Video Board' },
    };

    const CSS = `
      /* main 插槽契约：height:100% 贴合插槽容器，内部自己滚动；
         绝不用绝对定位 inset:0（会把 shell 侧边栏盖住）。对照 dshShorts。 */
      .dshBoard {
        height: 100%; box-sizing: border-box; display: flex; min-height: 0; min-width: 0;
        overflow: hidden;
        background: var(--dsw-alias-bg-base, #0b0f16);
      }
      .dshBoardFrame { flex: 1; min-width: 0; min-height: 0; border: 0; background: #0b0f16; }
    `;

    /** 视频看板图标：带播放键的监视器。 */
    function BoardIcon(props) {
      const size = props?.size ?? 20;
      return h('svg', {
        viewBox: '0 0 24 24', width: size, height: size, 'aria-hidden': true,
        style: { display: 'block', color: props?.active === true ? 'var(--dsw-alias-brand-primary)' : 'currentColor' },
      },
      h('rect', { x: 3.2, y: 4.2, width: 17.6, height: 13.6, rx: 2.4, fill: 'none', stroke: 'currentColor', strokeWidth: 1.5, opacity: 0.7 }),
      h('path', { d: 'M10.2 8.4l4.6 2.6-4.6 2.6z', fill: 'currentColor', opacity: 0.85 }),
      h('path', { d: 'M8 21h8M12 18v3', stroke: 'currentColor', strokeWidth: 1.5, strokeLinecap: 'round', opacity: 0.7 }));
    }

    /** One board page = iframe（宿主代理负责兜底拉起后端 + down 态提示页）。
     *  2026-11-08 教训：client 曾用 fetch('/api/svboard') 探测后端状态，
     *  但宿主对该类路由有鉴权层，探测永远 401 → 永远显示"没在跑"。
     *  iframe → /boardview prefix 代理这条路无鉴权且已验证工作，页面自身
     *  5s 轮询 + 兜底页自动刷新，天然自愈——client 不再持有任何状态。 */
    function makeBoardPage(def) {
      return function () {
        const [nonce, setNonce] = useState(0);
        useEffect(() => {
          const timer = setInterval(() => setNonce((v) => v + 1), 5 * 60 * 1000);
          return () => clearInterval(timer);
        }, []);
        return h('div', { className: 'dshBoard' },
          h('style', null, CSS),
          h('iframe', {
            className: 'dshBoardFrame',
            key: nonce,
            src: def.mount + def.page,
            title: def.label,
            sandbox: 'allow-scripts allow-same-origin allow-forms allow-modals allow-downloads',
          }));
      };
    }

    return {
      inject: ['slots', 'locale'],
      apply(ctx) {
        ctx.effect(() => ctx.locale.register('svboard', { zh: zh.board, en: en.board }), 'svboard: dictionaries');

        const defs = [
          { ...BOARD, label: zh.board.panel, icon: BoardIcon },
        ];

        for (const def of defs) {
          const Page = makeBoardPage(def);
          const icon = def.icon;
          ctx.effect(() => ctx.slots.inject('sidebar.panellist', () => ctx.slots.register({
            name: 'sidebar.panellist',
            id: def.id,
            order: def.order,
            label: () => def.label,
            locale: def.ns,
          }, icon)), `svboard: panel ${def.id}`);
          ctx.effect(() => ctx.slots.inject('main', () => ctx.slots.register({
            name: 'main',
            key: def.id,
            locale: def.ns,
          }, Page)), `svboard: main ${def.id}`);
        }
      },
    };
  },
});
