"""两种负载形态：固定 worker 的闭环负载（默认），或按泊松到达率派发的
开环负载（arrival_rate 给定时）。warmup 在测量窗口之外。

开环为什么存在：闭环下 worker 必须等上一请求完成才发下一个，服务端一旦
排队，客户端自动降速——量到的延迟只是「被限速后的延迟」，队列有多长
永远看不见（coordinated omission）。开环按与完成无关的到达时刻派发，
延迟从预定时刻起算，排队原形毕露。两份报告的负载形态不同即不可比
（gate 的 _check_load_shape），不能拿开环 TTFT 去比闭环基线。
"""
import asyncio
import hashlib
import math
import random
import time
from dataclasses import asdict, replace
from urllib.parse import urlsplit

import httpx

from .client import measure_request
from .hardware import Collector, fingerprint
from .lag import LagMonitor
from .metrics import summarize
from .models import RequestRecord


class BenchmarkFailed(Exception):
    """测量过程中基础设施失败（warmup 请求失败等）→ CLI 退出码 1，而非「用法错误 2」。"""


async def run_benchmark(*, endpoint, model, prompt, requests=8, concurrency=1,
                        max_tokens=32, warmup=0, timeout_s=60, profile='unspecified', api_key=None,
                        slo_ttft_ms=None, slo_tpot_ms=None, sampler=None,
                        sample_interval_s=0.25, capture_outputs=False,
                        temperature=0, top_p=None, seed=None, prompts=None,
                        server_env=None, arrival_rate=None, arrival_seed=0):
    for key, value in [('requests', requests), ('concurrency', concurrency), ('max_tokens', max_tokens)]:
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise ValueError(f'{key} must be a positive integer')
    if not isinstance(warmup, int) or warmup < 0:
        raise ValueError('warmup must be a nonnegative integer')
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        raise ValueError('timeout must be finite and positive')
    url = urlsplit(endpoint)
    bad_endpoint = (url.scheme not in ('http', 'https') or not url.hostname
                    or url.username or url.password or url.query or url.fragment)
    if bad_endpoint:
        raise ValueError('endpoint must be http(s), without userinfo, query or fragment')
    headers = {'Authorization': f'Bearer {api_key}'} if api_key else {}
    # 采样参数：默认贪心（temperature=0，与历史行为一致）；显式传入才带 top_p/seed。
    # 校验 fail-closed：非法值直接拒跑，不静默回退成贪心。
    if not isinstance(temperature, (int, float)) or isinstance(temperature, bool) \
            or not (0 <= temperature <= 2):
        raise ValueError('temperature must be a number in [0, 2]')
    if top_p is not None and (not isinstance(top_p, (int, float))
                              or isinstance(top_p, bool) or not (0 < top_p <= 1)):
        raise ValueError('top_p must be a number in (0, 1]')
    if seed is not None and (not isinstance(seed, int) or isinstance(seed, bool) or seed < 0):
        raise ValueError('seed must be a nonnegative integer')
    # 开环参数校验（fail-closed，与 seed 同口径）：arrival_rate 给定时必须是
    # 有限正数；arrival_seed 必须是非负整数（调度偏移可复现，但延迟读数仍是实测）。
    if arrival_rate is not None and (isinstance(arrival_rate, bool)
                                     or not isinstance(arrival_rate, (int, float))
                                     or not math.isfinite(arrival_rate) or arrival_rate <= 0):
        raise ValueError('arrival_rate must be finite and positive')
    if not isinstance(arrival_seed, int) or isinstance(arrival_seed, bool) or arrival_seed < 0:
        raise ValueError('arrival_seed must be a nonnegative integer')
    # 多 prompt 独立样本口径（verdict-matrix 补充发现 2）：单 prompt × 单 seed
    # 的 N 个请求是同一 query 的 N 份拷贝，divergence_rate 的分母是槽位数
    # 不是独立 query。prompts 给定时每请求用自己的 prompt、seed+i 独立种子。
    if prompts is not None:
        prompts = list(prompts)
        if len(prompts) != requests:
            raise ValueError(f'prompts must have exactly {requests} entries, got {len(prompts)}')
        if not all(isinstance(p, str) and p for p in prompts):
            raise ValueError('prompts entries must be nonempty strings')
        request_prompts = prompts
        request_seeds = [None if seed is None else seed + i for i in range(requests)]
        prompt_sha256 = hashlib.sha256(
            ''.join(hashlib.sha256(p.encode()).hexdigest() for p in prompts).encode()
        ).hexdigest()
    else:
        request_prompts = [prompt] * requests
        request_seeds = [seed] * requests
        prompt_sha256 = hashlib.sha256(prompt.encode()).hexdigest()

    def _payload_for(i):
        payload = {'model': model, 'messages': [{'role': 'user', 'content': request_prompts[i]}],
                   'max_tokens': max_tokens, 'temperature': temperature, 'stream': True,
                   'stream_options': {'include_usage': True}}
        if top_p is not None:
            payload['top_p'] = top_p
        if request_seeds[i] is not None:
            payload['seed'] = request_seeds[i]
        return payload

    payload = _payload_for(0)
    if arrival_rate is not None:
        # 开环：连接池不能成为客户端侧的闭环瓶颈（那会把排队又藏回去），
        # 上限放宽到全部请求可同时在飞；排队只允许发生在服务端。
        limits = httpx.Limits(max_connections=requests,
                              max_keepalive_connections=min(requests, 64))
    else:
        limits = httpx.Limits(
            max_connections=concurrency, max_keepalive_connections=concurrency
        )
    async with httpx.AsyncClient(headers=headers, limits=limits, trust_env=False) as client:
        for i in range(warmup):
            rec = await measure_request(client, payload, index=i, path=endpoint, timeout_s=timeout_s)
            if not rec.ok:
                # 基础设施失败（如服务端 500）属于「本轮不通过」，不是用法错误
                raise BenchmarkFailed(f'warmup failed: {rec.error}')
        workers = min(concurrency, requests)
        queue: asyncio.Queue = asyncio.Queue()
        for i in range(requests):
            queue.put_nowait(i)
        for _ in range(workers):
            queue.put_nowait(None)  # 每个 worker 收到一个 sentinel 后退出
        records = []

        async def worker():
            while True:
                index = await queue.get()
                if index is None:
                    return
                try:
                    rec = await measure_request(client, _payload_for(index), index=index,
                                                path=endpoint, timeout_s=timeout_s,
                                                capture_text=capture_outputs)
                except Exception as exc:  # 兜底：单请求的意外异常绝不能中断整批
                    rec = RequestRecord(index=index, ok=False, latency_ms=0.0,
                                        error=f'internal error: {type(exc).__name__}')
                records.append(rec)

        async def dispatch_one(index, origin):
            dispatched_at = time.perf_counter()
            try:
                rec = await measure_request(client, _payload_for(index), index=index,
                                            path=endpoint, timeout_s=timeout_s,
                                            capture_text=capture_outputs,
                                            origin_t0=origin)
            except Exception as exc:  # 与 worker 同口径：单请求意外不中断整批
                rec = RequestRecord(index=index, ok=False, latency_ms=0.0,
                                    started_at=origin,
                                    error=f'internal error: {type(exc).__name__}')
            return replace(rec, scheduled_lag_ms=(dispatched_at - origin) * 1000)

        collector = Collector(sampler, interval_s=sample_interval_s) if sampler is not None else None
        if collector is not None:
            collector.start()  # 先采一次窗口起点，再开线程
        # 客户端 lag 与负载同窗口采样：它衡量的是「这一轮的数字有多可信」，
        # 不是服务端性能；放在窗口内才能抓住高并发下的客户端排队（papers.md A1）。
        monitor = LagMonitor()
        await monitor.start()
        start = time.perf_counter()
        if arrival_rate is not None:
            # 泊松到达：间隔 ~ Exp(rate)，用逆 CDF 手工生成（-ln(1-U)/rate）。
            # 不用 rng.expovariate：其参数语义在 3.12 前后从「均值」翻转成
            # 「率」，传错方向会让调度慢上千倍而表面上只是「跑得很久」。
            # 固定种子 → 调度可复现，延迟仍是实测读数。
            rng = random.Random(arrival_seed)
            offsets = []
            t = 0.0
            for _ in range(requests):
                u = rng.random()
                t += -math.log(1.0 - u) / float(arrival_rate)
                offsets.append(t)
            tasks = []

            async def pump():
                for index, off in enumerate(offsets):
                    origin = start + off
                    delay = origin - time.perf_counter()
                    if delay > 0:
                        await asyncio.sleep(delay)
                    tasks.append(asyncio.create_task(dispatch_one(index, origin)))

            await pump()
            records = list(await asyncio.gather(*tasks))
        else:
            await asyncio.gather(*(worker() for _ in range(workers)))
        duration = time.perf_counter() - start
        lag_block = await monitor.stop()
        # 统一形状：client 块与 hardware 块一样是「容器 + 子字段」，
        # 下游（metrics/gate/report）一律读 client["lag_ms"]["p95_ms"]。
        # 曾经直接塞平铺 stats，导致 client_lag_p95_ms 恒为 null（静默缺陷）。
        client_block = ({"timing": "asyncio-event-loop", "lag_ms": lag_block}
                        if lag_block is not None else None)
        hardware_block = collector.stop() if collector is not None else None
    records.sort(key=lambda r: r.started_at)
    config = {'protocol': 'openai-sse-v1', 'model': model, 'concurrency': concurrency,
              'max_tokens': max_tokens, 'requests': requests, 'warmup': warmup,
              'prompt_sha256': prompt_sha256,
              'profile': profile, 'temperature': temperature, 'timeout_s': timeout_s,
              'top_p': top_p, 'seed': seed,
              'hardware': fingerprint(hardware_block),
              'client_timing': 'asyncio-event-loop'}
    if server_env is not None:
        # 服务端配置声明（如 {"VLLM_BATCH_INVARIANT": "1"}）必须进报告，
        # 否则「batch 改变输出」这件事无法归因：是缺陷还是该 flag 的预期行为。
        # fail-closed：显式声明才写；不声明就保持缺键（未声明 ≠ 默认值）。
        config['server_env'] = dict(sorted(server_env.items()))
    if arrival_rate is not None:
        # 与 server_env 同惯例：显式声明才写键。闭环报告保持缺键，
        # gate 把缺键读成 closed-loop，与老报告互比不变。
        # 注意 concurrency 参数在开环下不进执行（连接上限=全部请求），
        # 但仍如实记录在 config——两份开环报告请用同一 --concurrency 复跑，
        # 否则 gate 按 CONFIG_KEYS 判不可比（保守方向）。
        config['load_mode'] = 'open-loop'
        config['arrival_rate'] = float(arrival_rate)
        config['arrival_seed'] = arrival_seed
    if capture_outputs:
        # invariance 闸的证据面：只收成功请求的输出文本，按请求序号排。
        # 失败请求由 error_rate/失败预算规则管，这里不掺和。
        config['capture_outputs'] = True
        outputs = [{'index': r.index, 'text': r.output_text}
                   for r in sorted(records, key=lambda x: x.index) if r.ok]
    else:
        outputs = None
    report = {'schema_version': 1, 'kind': 'run', 'config': config, 'duration_s': duration,
              'records': [asdict(r) for r in records],
              'hardware': hardware_block, 'client': client_block,
              'summary': summarize(records, duration, slo_ttft_ms=slo_ttft_ms,
                                   slo_tpot_ms=slo_tpot_ms, hardware=hardware_block,
                                   client=client_block)}
    if outputs is not None:
        report['outputs'] = outputs
    return report
