# 测试任务

审查以下 Python 代码，以 JSON 格式指出 bug 并给出修复：

```python
import threading

class Counter:
    def __init__(self):
        self.value = 0

    def increment(self):
        self.value += 1

counter = Counter()
threads = [threading.Thread(target=counter.increment) for _ in range(1000)]
for t in threads:
    t.start()
for t in threads:
    t.join()
print(counter.value)  # 预期 1000，实际可能小于 1000
```
