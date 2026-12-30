#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""触发 Jenkins Job、轮询执行结果，并在构建结束后输出 Job 执行日志。

依赖:
    python3 -m pip install python-jenkins

运行前通过环境变量（推荐）或命令行参数提供 Jenkins 地址与凭据:
    JENKINS_URL        Jenkins 地址，例如 https://jenkins.example.com
    JENKINS_USER       Jenkins 用户名
    JENKINS_API_TOKEN  用户名对应的 API Token（也可以用密码，但不推荐）
    JENKINS_JOB        可选，未通过 --job 指定时使用

示例:
    export JENKINS_URL=https://jenkins.example.com
    export JENKINS_USER=ci-bot
    export JENKINS_API_TOKEN=xxxxxxxx
    python3 run_jenkins_job.py --job ubs-engine --param BRANCH=main --param DEBUG=false

退出码:
    0    构建成功（SUCCESS）
    1    构建已结束但结果不是 SUCCESS，或队列中的构建被取消
    2    参数错误、依赖缺失、连接失败或 Jenkins 接口异常
    3    排队或构建等待超时
    130  被用户中断（Ctrl+C）
"""

from __future__ import annotations

import argparse
import logging
import math
import os
import sys
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

try:
    import jenkins
except ImportError:  # 延迟到 main 中提示，保证 --help 在没有依赖时也能使用
    jenkins = None  # type: ignore[assignment]


EXIT_SUCCESS = 0
EXIT_BUILD_FAILED = 1
EXIT_ERROR = 2
EXIT_TIMEOUT = 3
EXIT_INTERRUPTED = 130

LOG_FORMAT = "%(asctime)s [%(levelname)s] %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


class BuildCancelledError(RuntimeError):
    """队列中的构建被取消，没有对应的构建号。"""


def configure_logging(level_name: str, log_file: Optional[str] = None) -> None:
    """把所有日志输出到标准错误，可选同时写入文件。"""
    root = logging.getLogger()
    root.setLevel(getattr(logging, level_name.upper(), logging.INFO))
    root.handlers.clear()

    formatter = logging.Formatter(LOG_FORMAT, datefmt=LOG_DATE_FORMAT)
    stream_handler = logging.StreamHandler(sys.stderr)
    stream_handler.setFormatter(formatter)
    root.addHandler(stream_handler)

    if log_file:
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)


def parse_parameters(items: Sequence[str]) -> Dict[str, str]:
    """把 KEY=VALUE 形式的参数列表解析为字典，Value 允许包含 '='。"""
    parameters: Dict[str, str] = {}
    for raw in items:
        if "=" not in raw:
            raise ValueError("构建参数格式错误: %r，应为 KEY=VALUE" % raw)
        key, value = raw.split("=", 1)
        key = key.strip()
        if not key:
            raise ValueError("构建参数格式错误: %r，KEY 不能为空" % raw)
        if key in parameters:
            logging.warning("构建参数 %s 重复指定，以最后一次的值为准", key)
        parameters[key] = value
    return parameters


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="触发 Jenkins Job 并轮询执行结果（基于 python-jenkins）。",
        epilog=(
            "示例:\n"
            "  export JENKINS_URL=https://jenkins.example.com\n"
            "  export JENKINS_USER=ci-bot\n"
            "  export JENKINS_API_TOKEN=xxxxxxxx\n"
            "  python3 run_jenkins_job.py --job ubs-engine --param BRANCH=main\n"
            "\n"
            "说明:\n"
            "  - 建议用环境变量传 API Token，避免出现在命令历史或进程列表中。\n"
            "  - --build-token 是 Job 配置的触发令牌，与 --api-token 不是同一个东西。\n"
            "  - 使用自签名 HTTPS 证书时，可以设置环境变量 PYTHONHTTPSVERIFY=0。\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--job",
        default=os.environ.get("JENKINS_JOB"),
        help="要触发的 Job 名称，支持 folder/job 形式；未指定时读取环境变量 JENKINS_JOB",
    )
    parser.add_argument(
        "--url",
        default=os.environ.get("JENKINS_URL"),
        help="Jenkins 地址；未指定时读取环境变量 JENKINS_URL",
    )
    parser.add_argument(
        "--user",
        default=os.environ.get("JENKINS_USER"),
        help="Jenkins 用户名；未指定时读取环境变量 JENKINS_USER",
    )
    parser.add_argument(
        "--api-token",
        default=os.environ.get("JENKINS_API_TOKEN"),
        help="Jenkins API Token；未指定时读取环境变量 JENKINS_API_TOKEN",
    )
    parser.add_argument(
        "--build-token",
        default=os.environ.get("JENKINS_BUILD_TOKEN"),
        help="Job 的触发令牌（可选）；未指定时读取环境变量 JENKINS_BUILD_TOKEN",
    )
    parser.add_argument(
        "--param",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="构建参数，可重复指定，例如 --param BRANCH=main --param DEBUG=false",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=5.0,
        help="轮询间隔（秒），默认 5",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=3600.0,
        help="从触发到构建结束的总超时（秒），默认 3600；0 表示不限制",
    )
    parser.add_argument(
        "--http-timeout",
        type=float,
        default=30.0,
        help="单次 Jenkins HTTP 请求的超时（秒），默认 30",
    )
    parser.add_argument(
        "--log-level",
        type=str.upper,
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="日志级别，默认 INFO",
    )
    parser.add_argument(
        "--log-file",
        default=None,
        help="可选，日志同时追加写入该文件（UTF-8）",
    )
    return parser


def _resolve_settings(args: argparse.Namespace) -> Tuple[str, str, Optional[str], Optional[str], Dict[str, str]]:
    """校验参数并返回 (job, url, user, api_token, parameters)。"""
    job = (args.job or "").strip()
    if not job:
        raise ValueError("必须通过 --job 或环境变量 JENKINS_JOB 指定 Job 名称")

    url = (args.url or "").strip()
    if not url:
        raise ValueError("必须通过 --url 或环境变量 JENKINS_URL 指定 Jenkins 地址")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Jenkins 地址必须以 http:// 或 https:// 开头，例如 https://jenkins.example.com")

    user = (args.user or "").strip()
    api_token = (args.api_token or "").strip()
    if bool(user) != bool(api_token):
        raise ValueError(
            "--user/JENKINS_USER 与 --api-token/JENKINS_API_TOKEN 必须同时提供，或同时留空以匿名访问"
        )

    if not math.isfinite(args.interval) or args.interval <= 0:
        raise ValueError("--interval 必须是大于 0 的有限数字")
    if not math.isfinite(args.http_timeout) or args.http_timeout <= 0:
        raise ValueError("--http-timeout 必须是大于 0 的有限数字")
    if not math.isfinite(args.timeout) or args.timeout < 0:
        raise ValueError("--timeout 不能小于 0（0 表示不限制）")

    parameters = parse_parameters(args.param)
    return job, url, user or None, api_token or None, parameters


def trigger_job(server: Any, job: str, parameters: Dict[str, str], build_token: Optional[str]) -> int:
    """触发构建，返回 Jenkins 队列项 ID。"""
    queue_id = server.build_job(job, parameters=parameters or None, token=build_token or None)
    queue_id = int(queue_id)
    logging.info("已触发 Jenkins Job %s（队列 ID: %s）", job, queue_id)
    return queue_id


def _ensure_not_timed_out(deadline: Optional[float], timeout: float, job: str, stage: str) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError("等待 Job %s %s超时（超过 %g 秒）" % (job, stage, timeout))


def _sleep_before_next_poll(interval: float, deadline: Optional[float]) -> None:
    sleep_seconds = interval
    if deadline is not None:
        sleep_seconds = min(interval, max(0.0, deadline - time.monotonic()))
    if sleep_seconds > 0:
        time.sleep(sleep_seconds)


def wait_for_executable(
    server: Any,
    job: str,
    queue_id: int,
    interval: float,
    deadline: Optional[float],
    timeout: float,
) -> Tuple[int, str]:
    """轮询队列项，直到 Jenkins 为其分配构建号，返回 (构建号, 构建地址)。"""
    last_reason: Optional[str] = None
    while True:
        _ensure_not_timed_out(deadline, timeout, job, "排队")
        item = server.get_queue_item(queue_id)
        executable = item.get("executable") or {}
        number = executable.get("number")
        if number is not None:
            build_url = executable.get("url") or ""
            logging.info("Job %s 已开始构建，构建号: #%s", job, number)
            if build_url:
                logging.info("构建地址: %s", build_url)
            return int(number), build_url

        if item.get("cancelled"):
            raise BuildCancelledError("Job %s 的队列项 %s 已被取消，构建未执行" % (job, queue_id))

        reason = item.get("why") or "等待可用执行器"
        if reason != last_reason:
            logging.info("Job %s 正在排队（队列 ID: %s）: %s", job, queue_id, reason)
            last_reason = reason
        else:
            logging.debug("Job %s 仍在排队（队列 ID: %s）: %s", job, queue_id, reason)

        _sleep_before_next_poll(interval, deadline)


def wait_for_build_result(
    server: Any,
    job: str,
    build_number: int,
    interval: float,
    deadline: Optional[float],
    timeout: float,
) -> str:
    """轮询构建信息，直到构建不再运行且有结果，返回结果字符串。"""
    logged_running = False
    logged_not_started = False
    while True:
        _ensure_not_timed_out(deadline, timeout, job, "构建")
        info = server.get_build_info(job, build_number)
        building = bool(info.get("building"))
        result = info.get("result")

        if not building and result:
            logging.info("Job %s #%s 构建结束，结果: %s", job, build_number, result)
            return str(result)

        if building:
            if not logged_running:
                logging.info("Job %s #%s 正在构建...", job, build_number)
                logged_running = True
        elif not logged_not_started:
            logging.info("Job %s #%s 尚未进入构建状态，继续等待...", job, build_number)
            logged_not_started = True

        _sleep_before_next_poll(interval, deadline)


def log_build_console(server: Any, job: str, build_number: int) -> None:
    """构建结束后通过 logging 输出 Jenkins 控制台日志。

    获取或输出日志失败时只记录告警，不影响基于构建结果的退出码。
    """
    logging.info("========== Job %s #%s 执行日志开始 ==========", job, build_number)
    try:
        console = server.get_build_console_output(job, build_number)
    except Exception as exc:  # 日志获取失败不应覆盖构建结果
        logging.warning("获取 Job %s #%s 执行日志失败: %s", job, build_number, exc)
        logging.debug("异常堆栈", exc_info=True)
    else:
        lines = (console or "").splitlines()
        if lines:
            for line in lines:
                # 使用 %s 占位符，避免日志内容中的 % 被当作格式化符号
                logging.info("%s", line)
        else:
            logging.info("（执行日志为空）")
    logging.info("========== Job %s #%s 执行日志结束 ==========", job, build_number)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _build_parser().parse_args(argv)
    configure_logging(args.log_level, args.log_file)

    if jenkins is None:
        logging.error("缺少依赖 python-jenkins，请先执行: python3 -m pip install python-jenkins")
        return EXIT_ERROR

    try:
        job, url, user, api_token, parameters = _resolve_settings(args)
    except ValueError as exc:
        logging.error("参数错误: %s", exc)
        return EXIT_ERROR

    logging.info("开始执行 Jenkins Job: %s（地址: %s）", job, url)
    if parameters:
        logging.info("本次构建参数: %s", ", ".join("%s=%s" % item for item in parameters.items()))
    else:
        logging.info("本次构建未指定参数")

    started_at = time.monotonic()
    deadline = None if args.timeout == 0 else started_at + args.timeout
    build_number: Optional[int] = None

    try:
        server = jenkins.Jenkins(url, username=user, password=api_token, timeout=args.http_timeout)
        queue_id = trigger_job(server, job, parameters, args.build_token)
        build_number, _ = wait_for_executable(server, job, queue_id, args.interval, deadline, args.timeout)
        result = wait_for_build_result(server, job, build_number, args.interval, deadline, args.timeout)
    except BuildCancelledError as exc:
        logging.error("%s", exc)
        return EXIT_BUILD_FAILED
    except TimeoutError as exc:
        logging.error("%s", exc)
        return EXIT_TIMEOUT
    except KeyboardInterrupt:
        logging.warning("已手动中断，停止轮询")
        return EXIT_INTERRUPTED
    except jenkins.JenkinsException as exc:
        logging.error("Jenkins 调用失败: %s", exc)
        return EXIT_ERROR
    except Exception as exc:  # 网络异常等未预期错误
        logging.error("执行失败: %s", exc)
        logging.debug("异常堆栈", exc_info=True)
        return EXIT_ERROR

    # 构建已结束（无论成功或失败），输出 Job 的完整控制台日志
    log_build_console(server, job, build_number)

    elapsed = time.monotonic() - started_at
    if result == "SUCCESS":
        logging.info(
            "Jenkins Job %s #%s 执行成功，结果: %s，总耗时: %.1f 秒",
            job,
            build_number,
            result,
            elapsed,
        )
        return EXIT_SUCCESS

    logging.error(
        "Jenkins Job %s #%s 执行结束但未成功，结果: %s，总耗时: %.1f 秒",
        job,
        build_number,
        result,
        elapsed,
    )
    return EXIT_BUILD_FAILED


if __name__ == "__main__":
    sys.exit(main())