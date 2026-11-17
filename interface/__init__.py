"""界面层（C 负责）：Streamlit 页面 + Mock 服务。

页面只允许通过 ``services.AppService``（或同签名的 ``MockAppService``）访问后端，
不得直接 import ``engines.*`` / ``inputs.*``。
"""
