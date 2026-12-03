/* 把 fetch 延迟 @@D@@ 毫秒 —— 拦**所有**请求。
 *
 * 背景：BUG-5 复现要连点多个筛选 tab，每次点击都发一次请求。
 * 全部延迟相同，才能保证「最后一次点击的请求最后返回」，
 * 从而验证「最后一次点击必须赢」（A 组断言）。
 * 与 hook_slow.js 的区别：那个只延迟 /api/items?，这个延迟全部。
 */
(() => {
  const DELAY = @@D@@;
  const _fetch = window.fetch;
  window.fetch = function (input, init) {
    return new Promise((resolve, reject) => {
      setTimeout(() => {
        _fetch.call(window, input, init).then(resolve, reject);
      }, DELAY);
    });
  };
})();
