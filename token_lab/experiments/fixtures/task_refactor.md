# 测试任务

重构以下函数，保持功能不变但提高可读性：

```python
def f(x,y,z):
    r=[]
    for i in range(len(x)):
        if x[i]>0:
            if y[i]<z:
                r.append(x[i]*y[i])
            else:
                r.append(x[i]*z)
        else:
            r.append(0)
    return r
```

请以 JSON 格式输出重构后的代码和改动说明。
