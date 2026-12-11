/**
 * Browser half of the shortvideo bundle: ONE sidebar entry over one backend.
 *
 *   视频工作台  → /videowork/        （上传实拍视频，时间线剪辑/拼接/导出；
 *                                      页内三个标签：生成素材 / 素材库 / 剪辑）
 *
 * 帧级剪辑台（/shortvideo → /app/…）仍在同一条后端上，但侧边栏不再有独立入口，
 * 工作台页面里也没有任何跳过去的链接——要直达只能手输 URL。
 *
 * The pages are thin shells. Both workbenches are the zero-build app served by
 * `ui/preview.py`, reached through the Host's prefix proxies, so they stay on
 * the same origin as the Harness window — no extra port to remember, and it
 * keeps working when the Harness is opened through a tunnel or another host.
 *
 * The Host guarantees the editor process is running before proxying, so these
 * pages only need to know: is it up, and what should the frame point at.
 */
window.__ModuleLoader__.load({
  id: '@local/dsh-shortvideo',
  factory(require) {
    const React = require('react');
    const h = React.createElement;
    const { useCallback, useEffect, useRef, useState } = React;

    /** Sidebar panel id + mount. One entry, one namespace. */
    const MEDIA = { ns: 'videowork', id: 'videowork', mount: '/videowork', page: '/', order: 22 };
    /** Host action route (service management). */
    const ROUTE = '/api/shortvideo';

    const zh = {
      media: { panel: '视频工作台', starting: '正在打开工作台…', failed: '工作台没打开', retry: '重试' },
    };
    const en = {
      media: { panel: 'Video Workbench', starting: 'Opening the workbench…', failed: 'The workbench did not open', retry: 'Retry' },
    };

    const CSS = `
      /* main 插槽契约（reports/04-panel-nav.md）：页面渲染在 shell 中央面板的普通流式
         容器里，容器自带确定高度——页面用 height:100% 贴合它、内部自己滚动。
         绝不能用「绝对定位 + inset:0」铺满：插槽包装层不是定位上下文，绝对定位会锚到
         更上层的定位祖先铺满整窗，把 shell 侧边栏/导航全部盖住 = 用户报的「无法返回」。
         对照实现：dsh-context 的 .lc-root（height:100% + overflow-y:auto）。
         不提供"新窗口打开/复制链接"之类的出口——用户要的是在 Harness 里看。 */
      .dshShorts {
        height: 100%; box-sizing: border-box; display: flex; min-height: 0; min-width: 0;
        overflow: hidden;
        /* 不给底色：页面自己有主题背景（默认浅色），兜底深色会在浅色页面加载前闪一帧黑 */
        background: transparent;
      }
      .dshShortsFrame { flex: 1; min-width: 0; min-height: 0; border: 0; background: transparent; }
      .dshShortsEmpty {
        flex: 1; display: grid; place-content: center; gap: 10px;
        text-align: center; padding: 30px;
      }
      .dshShortsEmptyTitle { font: 600 14px/1.4 inherit; color: var(--dsw-alias-text-l1, #e9edf3); }
      .dshShortsEmptyBody {
        font: 12px/1.8 inherit; color: var(--dsw-alias-text-l3, #8b93a1);
        max-width: 520px; white-space: pre-wrap;
      }
      .dshShortsBtn {
        justify-self: center; font: 500 11.5px/1 inherit; padding: 6px 12px; border-radius: 6px;
        cursor: pointer; color: var(--dsw-alias-text-l2, #c6ccd6);
        background: var(--dsw-alias-bg-l2, #14181e);
        border: 1px solid var(--dsw-alias-border-l2, #2a2f38);
      }
      .dshShortsBtn:hover { color: var(--dsw-alias-text-l1, #fff); border-color: var(--dsw-alias-border-l3, #3a4150); }
    `;

    /** 视频工作台图标：胶片帧。 */
    function MediaIcon(props) {
      const size = props?.size ?? 20;
      return h('svg', {
        viewBox: '0 0 24 24', width: size, height: size, 'aria-hidden': true,
        style: { display: 'block', color: props?.active === true ? 'var(--dsw-alias-brand-primary)' : 'currentColor' },
      },
      h('rect', { x: 3.2, y: 5.2, width: 17.6, height: 13.6, rx: 2.6, fill: 'none', stroke: 'currentColor', strokeWidth: 1.5, opacity: 0.7 }),
      h('rect', { x: 6.2, y: 8.2, width: 4.4, height: 2.6, rx: 0.6, fill: 'currentColor', opacity: 0.55 }),
      h('rect', { x: 13.4, y: 8.2, width: 4.4, height: 2.6, rx: 0.6, fill: 'currentColor', opacity: 0.55 }),
      h('rect', { x: 6.2, y: 12.6, width: 4.4, height: 2.6, rx: 0.6, fill: 'currentColor', opacity: 0.35 }),
      h('rect', { x: 13.4, y: 12.6, width: 4.4, height: 2.6, rx: 0.6, fill: 'currentColor', opacity: 0.55 }));
    }

    /** One workbench page = status shell + iframe of the mounted app. */
    function makePage(def) {
      return function () {
        /** '' | 'starting' | 'running' | 'failed' */
        const [phase, setPhase] = useState('');
        const [detail, setDetail] = useState('');
        const [nonce, setNonce] = useState(0);
        const mounted = useRef(true);

        async function call(action) {
          const response = await fetch(ROUTE, {
            method: 'POST',
            headers: { 'content-type': 'application/json' },
            body: JSON.stringify({ action }),
          });
          const data = await response.json().catch(() => ({}));
          if (!response.ok || data?.error !== undefined) throw new Error(data?.error ?? `HTTP ${response.status}`);
          return data;
        }

        const boot = useCallback(async () => {
          setPhase('starting');
          setDetail('');
          try {
            const state = await call('start');
            if (!mounted.current) return;
            if (state.running !== true) throw new Error(state.error ?? '服务没有启动');
            setNonce((value) => value + 1);
            setPhase('running');
          } catch (error) {
            if (!mounted.current) return;
            setPhase('failed');
            setDetail(String(error?.message ?? error));
          }
        }, []);

        useEffect(() => {
          mounted.current = true;
          boot();
          return () => { mounted.current = false; };
        }, [boot]);

        return h('div', { className: 'dshShorts' },
          h('style', null, CSS),
          phase === 'running'
            ? h('iframe', {
              className: 'dshShortsFrame',
              key: nonce,
              src: def.mount + def.page,
              title: def.label,
              // allow-same-origin 是必须的（工作台要读写自己的 /api）；
              // 不放 allow-popups / allow-top-navigation —— 里面任何跳转都不能把
              // Harness 窗口带到别的地址去。
              sandbox: 'allow-scripts allow-same-origin allow-forms allow-modals allow-downloads',
            })
            : h('div', { className: 'dshShortsEmpty' },
              h('div', { className: 'dshShortsEmptyTitle' }, phase === 'failed' ? def.failed : def.starting),
              detail === '' ? null : h('div', { className: 'dshShortsEmptyBody' }, detail),
              h('button', { className: 'dshShortsBtn', onClick: boot }, def.retry)));
      };
    }

    return {
      inject: ['slots', 'locale'],
      apply(ctx) {
        // 面板字典：面板标题 + 服务启停文案共用一套措辞
        ctx.effect(() => ctx.locale.register('videowork', { zh: zh.media, en: en.media }), 'videowork: dictionaries');

        const defs = [
          { ...MEDIA, label: zh.media.panel, failed: zh.media.failed,
            starting: zh.media.starting, retry: zh.media.retry, icon: MediaIcon },
        ];

        for (const def of defs) {
          const Page = makePage(def);
          const icon = def.icon;
          ctx.effect(() => ctx.slots.inject('sidebar.panellist', () => ctx.slots.register({
            name: 'sidebar.panellist',
            id: def.id,
            order: def.order,
            label: () => def.label,
            locale: def.ns,
          }, icon)), `shortvideo: panel ${def.id}`);
          ctx.effect(() => ctx.slots.inject('main', () => ctx.slots.register({
            name: 'main',
            key: def.id,
            locale: def.ns,
          }, Page)), `shortvideo: main ${def.id}`);
        }
      },
    };
  },
});
