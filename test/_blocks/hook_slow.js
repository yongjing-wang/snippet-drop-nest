/* 制造「过期响应」的 fetch 钩子（BUG-5 竞态验收 · B 组）。
 *
 * 场景：切筛选时，上一次加载还没回来，这次切换就发了出去。
 * 如果旧响应后到，它就可能盖掉新筛选的数据 —— 这正是 BUG-5 的症状。
 *
 * 做法：**只延迟「不带 state 参数的那次请求」**（也就是切筛选之前
 * 已经在飞的那次全量加载），让带 state= 的新请求先回来。
 * 于是旧响应必然后到，正好构造出"过期响应覆盖新数据"的场景。
 *
 * @@D@@ 会被替换成延迟毫秒数（见 qa_race_extra.py 的 hook()）。
 */
(() => {
  const DELAY = @@D@@;
  const _fetch = window.fetch;
  window.fetch = function (input, init) {
    const url = typeof input === 'string' ? input : (input && input.url) || '';
    // 只延迟 /api/items? 且**不带 state=** 的请求
    if (url.includes('/api/items?') && !url.includes('state=')) {
      return new Promise((resolve, reject) => {
        setTimeout(() => {
          _fetch.call(window, input, init).then(resolve, reject);
        }, DELAY);
      });
    }
    return _fetch.call(window, input, init);
  };
})();
