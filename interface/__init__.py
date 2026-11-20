"""界面层（C 负责）：Streamlit 页面 + 降级服务。

页面只允许通过 ``services.AppService``（或同签名的 ``MockAppService``）访问后端，
不得直接 import ``engines.*`` / ``inputs.*``。

D9 之后 ``MockAppService`` 是**默认服务**且已是"真实引擎 + 兜底"：
名字是历史遗留（早期它只造假数据），行为是真实委托，降级会记进 ``degradations``
并在侧边栏显示。
"""
