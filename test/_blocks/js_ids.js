/* 返回当前列表里所有条目的 data-id 数组。
 * 用途：qa_race_extra.py 的 A 组「无重复条目（data-id 唯一）」断言。 */
() => Array.from(document.querySelectorAll('#list .item')).map(el => el.dataset.id)
