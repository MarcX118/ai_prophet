"""论文分析节点 - 大模型深度分析论文内容"""
import os
import json
import re
import time
import datetime
import logging
from typing import Any, Dict, List
from jinja2 import Template
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from llm_client import chat_completion
from graphs.state import PaperAnalysisInput, PaperAnalysisOutput

logger = logging.getLogger(__name__)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        logger.warning(f"{name} 配置无效，使用默认值 {default}")
        return default


def paper_analysis_node(state: PaperAnalysisInput, config: RunnableConfig, runtime: Runtime[Context]) -> PaperAnalysisOutput:
    """
    title: 论文分析
    desc: 使用大模型对SCI论文进行深度分析，拆解研究方法、创新点与落地价值
    integrations: 大语言模型
    """
    paper_text: str = state.paper_text

    if not paper_text:
        return PaperAnalysisOutput(paper_analysis="")

    # 读取配置文件
    cfg_file: str = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "..", "config", "paper_analysis_llm_cfg.json")
    with open(cfg_file, 'r', encoding='utf-8') as fd:
        _cfg: Dict[str, Any] = json.load(fd)

    llm_config: Dict[str, Any] = _cfg.get("config", {})
    sp: str = _cfg.get("sp", "")
    up: str = _cfg.get("up", "")

    temperature: float = float(llm_config.get("temperature", 0.3))
    max_tokens: int = int(llm_config.get("max_completion_tokens", 8192))
    up_tpl = Template(up)

    # 长论文采用分块分析 + 汇总，避免旧版短文本截断造成正文缺失。
    chunk_size: int = max(4000, _env_int("PAPER_CHUNK_SIZE", 12000))
    max_chars: int = max(chunk_size, _env_int("PAPER_MAX_CHARS", 60000))
    overlap: int = min(800, max(0, _env_int("PAPER_CHUNK_OVERLAP", 400)))
    source_text: str = paper_text[:max_chars]

    if len(source_text) <= chunk_size:
        analysis = chat_completion(
            system_prompt=sp,
            user_prompt=up_tpl.render({"paper_text": source_text}),
            temperature=temperature,
            max_tokens=max_tokens,
        )
    else:
        chunks: List[str] = []
        start = 0
        while start < len(source_text):
            end = min(len(source_text), start + chunk_size)
            chunks.append(source_text[start:end])
            if end >= len(source_text):
                break
            start = end - overlap

        partial_analyses: List[str] = []
        total = len(chunks)
        for index, chunk in enumerate(chunks, 1):
            chunk_prompt = (
                f"以下是论文第 {index}/{total} 部分。请提取本部分的研究问题、方法、"
                "实验、关键数据、结论、局限和创新点，保留可用于最终综合的具体信息。\n\n"
                + chunk
            )
            partial_analyses.append(chat_completion(
                system_prompt=sp,
                user_prompt=chunk_prompt,
                temperature=temperature,
                max_tokens=min(max_tokens, 4096),
            ))

        synthesis_prompt = (
            "请将下面各部分分析综合成一份完整、去重、结构连贯的中文论文精析报告。"
            "必须覆盖研究背景、核心问题、方法、实验与关键数据、创新点、局限性、"
            "应用价值和通俗总结；不得虚构分段分析中没有的信息。\n\n"
            + "\n\n===== 分段分析 =====\n\n".join(partial_analyses)
        )
        analysis = chat_completion(
            system_prompt=sp,
            user_prompt=synthesis_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
        )

        if len(paper_text) > max_chars:
            logger.warning(
                f"论文文本共 {len(paper_text)} 字符，按 PAPER_MAX_CHARS={max_chars} 分析前部内容"
            )

    logger.info(f"论文分析完成，共 {len(analysis)} 字符")
    return PaperAnalysisOutput(paper_analysis=analysis)
