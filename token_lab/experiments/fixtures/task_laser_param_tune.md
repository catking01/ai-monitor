# 锁模参数优化任务

基于 NPE 锁模模拟结果，优化参数以实现以下目标：
- GDD: 25 ps²
- 输出能量: 60 nJ
- 光谱宽度: 5 nm (FWHM)
- 脉冲宽度: 10 ps
- 光谱需要 8 个旁峰（两边总共）

当前腔内元件顺序：passive fiber → YDF → passive fiber → QWP → HWP → PBS → HWP → Filter → Martinez 展宽器 → ISO

可调节参数：5 个波片角度、泵浦功率、滤波器带宽。

请以 JSON 格式输出优化方案，不要覆盖原结果。
