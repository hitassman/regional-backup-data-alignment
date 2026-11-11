"""精确快照缓存。以完整设备状态为键复用正式回放器计算结果，输出同一个Snapshot语义；没有近似功耗或第二套流量公式。供求解阶段减少重复计算。"""

from collections import OrderedDict
from search.state import CaptureEngine


class FastCaptureEngine(CaptureEngine):
    def __init__(self, data, traffic, cache_limit=4096):
        super().__init__(data, traffic)
        self.cache_limit = cache_limit
        self._cache = OrderedDict()
        self.cache_hits = 0
        self.cache_misses = 0

    def _snapshot(self, groups, off, alive, outage):
        """完整状态命中则返回缓存Snapshot，否则调用正式快照并按原LRU上限淘汰。

        输入组状态、关闭RRU、存活电源及空outage。返回值与正式回放一致；
        V2入口拒绝非空外部状态，因此缓存键不含旧外部掉电字段。
        录制回放时命中也必须记录状态，否则事件与快照数量会错位。
        """
        key = (tuple(sorted(groups.items())), frozenset(off), frozenset(alive))
        if key in self._cache:
            self.cache_hits += 1
            value = self._cache[key]
            self._cache.move_to_end(key)
            if getattr(self, "_recording", False):
                self.captured.append((dict(groups), set(off), set(alive), set(outage), value))
            return value
        self.cache_misses += 1
        value = super()._snapshot(groups, off, alive, outage)
        if self.cache_limit:
            self._cache[key] = value
            if len(self._cache) > self.cache_limit:
                self._cache.popitem(last=False)
        return value
