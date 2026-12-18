# 星火智稿 · 私有模型微调与推理接入

本文档说明如何基于「星火智稿」人工审定通过的金标脚本，使用 Hugging Face Transformers、TRL 与 PEFT 进行轻量化 LoRA 微调，并通过 vLLM 将自有权重接入工作台。训练环境与推理环境分别安装，工作台 API 可在 Windows 或容器中运行，vLLM 服务可运行在 Linux 或 WSL 的 GPU 环境。

每个 JSONL 记录包括一个 `messages` 数组，以人工审定的助手回答结束。输入支持项目已有的 `messages`、`metadata` 导出格式，仅助手的最后一条回答参与损失计算。训练前准备好有权使用的样本和独立的验证集。

```json
{"messages":[{"role":"user","content":"按给定商品事实和已确认的开头结构编写脚本。"},{"role":"assistant","content":"这里填写人工审定的完整分段脚本。"}]}
```

在训练虚拟环境中，从仓库根目录运行以下命令。模型目录应包含权重、分词器和聊天模板。将数据路径和模型名替换为实际值。

```sh
python -m pip install -r services/training/requirements.txt
python services/training/train_lora.py --model /models/Qwen2.5-3B-Instruct --data /data/train.jsonl --eval-data /data/holdout.jsonl --output /models/script-adapter-v1
```

成功后目录包含 `adapter_model.safetensors`、`adapter_config.json`、分词器和训练摘要。推理时使用训练所用的同一基础权重。在单独的 vLLM 环境中启动 Qwen2.5 的工具调用服务。

```sh
vllm serve /models/Qwen2.5-3B-Instruct --enable-lora --max-lora-rank 16 --lora-modules script-studio=/models/script-adapter-v1 --enable-auto-tool-choice --tool-call-parser hermes --host 127.0.0.1 --port 8120
```

环境默认值 `STUDIO_MODEL_MODE=test` 用于本地联调。首次部署时可以设为 `production`，之后管理员可在工作台设置中切换研究模型，选择保存在 PostgreSQL。将 `STUDIO_CHAT_BASE_URL` 设为 API 能访问的独立推理地址，同主机运行时可填 `http://127.0.0.1:8120/v1`；容器部署时使用对应私有网络地址。将 `STUDIO_CHAT_MODEL` 设为 `script-studio`，有推理服务密钥时填写 `STUDIO_CHAT_API_KEY`。生产模式会校验独立模型配置，缺少配置时返回服务未就绪。卖点提取、检索规划、工具调用和脚本生成会请求选定的模型。现有 1024 维 embedding 服务可继续为 pgvector 建索引。更换基础模型时按其工具模板配置 vLLM 解析器。
