#!/usr/bin/env python
# -*- coding:utf-8 -*-
import argparse
import requests
import json
import os
import re
import time


def parse_cli_args():
    parser = argparse.ArgumentParser(description='Send test result message')
    parser.add_argument('--title', '-t', help='test title', default="")
    parser.add_argument('--result', '-r', help='test result', default="")
    parser.add_argument('--result-file', help='KBCLI matrix result file in plan order')
    parser.add_argument('--url', '-u', help='webhook url', default="")
    parser.add_argument('--job-url', '-ju', help='github job url', default="")
    parser.add_argument('--send-type', '-st', help='test type', default="")
    return parser.parse_args()


def remove_ansi_escape_sequences(text):
    ansi_escape = re.compile(r'\x1B[@-_][0-?]*[ -/]*[@-~]')
    return ansi_escape.sub('', text)


def colorize_status(status_str):
    if "[PASSED]" in status_str:
        status_str = status_str.replace(f"[PASSED]", f"<font color='green'>[PASSED]</font>")
    elif "[FAILED]" in status_str:
        status_str = status_str.replace(f"[FAILED]", f"<font color='red'>[FAILED]</font>")
    elif "[SKIPPED]" in status_str:
        status_str = status_str.replace("[SKIPPED]", "<font color='grey'>[SKIPPED]</font>")
    else:
        pattern = r'(\d+)(Passed|Failed)'
        matches = re.findall(pattern, status_str)
        for match in matches:
            count, status = match
            if status == 'Passed':
                status_str = status_str.replace(f"{count}Passed", f"<font color='green'>{count}Passed</font>")
            elif status == 'Failed':
                status_str = status_str.replace(f"{count}Failed", f"<font color='red'>{count}Failed</font>")
    return status_str


def get_status_str_color(status_str):
    status_str = remove_ansi_escape_sequences(status_str)
    if "SUCCESS!" in status_str or "Passed" in status_str:
        status_str = status_str.replace(f"" + status_str + "",
                                        f"<font color='green'>" + status_str + "</font>")
    elif "FAIL!" in status_str or "Failed" in status_str:
        status_str = status_str.replace(f"" + status_str + "",
                                        f"<font color='red'>" + status_str + "</font>")
    elif "Pending" in status_str:
        status_str = status_str.replace(f"" + status_str + "",
                                        f"<font color='orange'>" + status_str + "</font>")
    elif "Skipped" in status_str:
        status_str = status_str.replace(f"" + status_str + "",
                                        f"<font color='blue'>" + status_str + "</font>")
    else:
        status_str = status_str.replace(f"" + status_str + "",
                                        f"<font color='grey'>" + status_str + "</font>")
    return status_str


def colorize_ginkgo_status(status_rets):
    status_str_ret = ""
    for i in range(len(status_rets)):
        status_str = status_rets[i]
        if "FAIL! --" in status_str or "SUCCESS! --" in status_str:
            status_strs = status_str.split("--")
            status_str_head = get_status_str_color(status_strs[0])
            status_str_end = get_status_str_color(status_strs[-1])
            status_str = status_str_head + "--" + status_str_end
        elif "Passed" in status_str or "Failed" in status_str or "Pending" in status_str or "Skipped" in status_str:
            status_str = get_status_str_color(status_str)
        else:
            continue
        if status_str_ret == "":
            status_str_ret = status_str
        else:
            status_str_ret = status_str_ret + "|" + status_str
    return status_str_ret


def send_message(url_v, result_v, title_v):
    print("send message")
    json_results = []
    json_ret = {
        "tag": "column_set",
        "flex_mode": "none",
        "background_style": "grey",
        "columns": [
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Test Type**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Test Result**",
                        "text_align": "center"
                    }
                ]
            }
        ]
    }
    json_results.append(json_ret)

    if result_v:
        result_array = result_v.split("##")
        for results in result_array:
            if results:
                ret = results.split("|")
                if len(ret) < 3:
                    continue
                ret_4 = colorize_status(ret[1])
                json_ret = {
                    "tag": "column_set",
                    "flex_mode": "none",
                    "background_style": "default",
                    "columns": [
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "top",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<a href='" + ret[2] + "'>" + ret[0] + "</a>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "top",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": ret_4,
                                    "text_align": "center"
                                }
                            ]
                        }
                    ],
                }
                json_results.append(json_ret)

    card = json.dumps({
        "header": {
            "template": "blue",
            "title": {
                "tag": "plain_text",
                "content": title_v
            }
        },
        "elements": json_results
    })
    body = json.dumps({"msg_type": "interactive", "card": card})
    headers = {"Content-Type": "application/json"}
    res = requests.post(url=url_v, data=body, headers=headers)
    print(res.text)


def send_performance_message(url_v, result_v, title_v, job_url_v):
    print("send performance message")
    json_results = []
    json_ret = {
        "tag": "column_set",
        "flex_mode": "none",
        "background_style": "grey",
        "columns": [
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**THREADS**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**QPS**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**TPS**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Latency(ms)**",
                        "text_align": "center"
                    }
                ]
            }
        ]
    }
    json_results.append(json_ret)
    if result_v:
        result_array = result_v.split("##")
        for results in result_array:
            if results:
                ret = results.split("#")
                json_ret = {
                    "tag": "column_set",
                    "flex_mode": "none",
                    "background_style": "default",
                    "columns": [
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "top",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<a href='" + job_url_v + "'>" + ret[0] + "</a>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "top",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<font color='green'>" + ret[1] + "</font>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "top",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<font color='green'>" + ret[2] + "</font>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "top",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<font color='green'>" + ret[3] + "</font>",
                                    "text_align": "center"
                                }
                            ]
                        }
                    ],
                }
                json_results.append(json_ret)

    card = json.dumps({
        "header": {
            "template": "blue",
            "title": {
                "tag": "plain_text",
                "content": title_v
            }
        },
        "elements": json_results
    })
    body = json.dumps({"msg_type": "interactive", "card": card})
    headers = {"Content-Type": "application/json"}
    res = requests.post(url=url_v, data=body, headers=headers)
    print(res.text)


def send_report_message(url_v, result_v, title_v):
    print("send report message")
    json_results = []
    json_ret = {
        "tag": "column_set",
        "flex_mode": "none",
        "background_style": "grey",
        "columns": [
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Report File**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 3,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Download Url**",
                        "text_align": "left"
                    }
                ]
            },
        ]
    }
    json_results.append(json_ret)
    if result_v:
        result_array = result_v.split("##")
        for results in result_array:
            if results:
                ret = results.split("|")
                json_ret = {
                    "tag": "column_set",
                    "flex_mode": "none",
                    "background_style": "default",
                    "columns": [
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<font color='orange'>" + ret[0] + "</font>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 3,
                            "vertical_align": "top",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<a href='" + ret[1] + "'>" + ret[1] + "</a>",
                                    "text_align": "left"
                                }
                            ]
                        }
                    ],
                }
                json_results.append(json_ret)

    card = json.dumps({
        "header": {
            "template": "orange",
            "title": {
                "tag": "plain_text",
                "content": title_v
            }
        },
        "elements": json_results
    })
    body = json.dumps({"msg_type": "interactive", "card": card})
    headers = {"Content-Type": "application/json"}
    res = requests.post(url=url_v, data=body, headers=headers)
    print(res.text)


def send_e2e_message(url_v, result_v, title_v):
    print("Sending message to Feishu bot...")
    headers = {"Content-Type": "application/json"}
    test_type, passed, failed, pending, skipped = parse_result(result_v)
    message = {
        "msg_type": "interactive",
        "card": {
            "config": {
                "wide_screen_mode": True
            },
            "header": {
                "title": {
                    "tag": "plain_text",
                    "content": title_v
                },
                "template": "blue"
            },
            "elements": [
                {
                    "tag": "div",
                    "text": {
                        "tag": "lark_md",
                        "content": f"Test Type: [{test_type}]({url_v})"
                    }
                },
                {
                    "tag": "div",
                    "fields": [
                        {
                            "is_short": True,
                            "text": {
                                "tag": "lark_md",
                                "content": f"**Test Result:**\n:green_circle: {passed}\n:red_circle: {failed}\n:yellow_circle: {pending}\n:blue_circle: {skipped}"
                            }
                        }
                    ]
                }
            ]
        }
    }
    response = requests.post(url, headers=headers, json=message)
    print(response.text)


_VERSION_TOKEN = re.compile(r"v?\d+(?:\.\d+)+(?:[-+][A-Za-z0-9.]+)*")


def _split_test_version(label):
    # engine/mode/1.2.3, engine/mode/4.4.2-BP3, engine/1.2.3, or installer-v2.3.73
    if "/" in label:
        parts = label.split("/")
        version_at = next((i for i, part in enumerate(parts) if _VERSION_TOKEN.fullmatch(part)), None)
        if version_at is None:
            return parts[0], "/".join(parts[1:]), ""
        return parts[0], "/".join(parts[1:version_at]), "/".join(parts[version_at:])
    matched = re.match(r"^(.*?)-(v\d.*)$", label)
    if matched:
        return matched.group(1), "", matched.group(2)
    return label, "", ""


def _check_installer_version_split():
    cases = {
        "postgresql/18.6.0": ("postgresql", "", "18.6.0"),
        "polardb-pg/2.0.16": ("polardb-pg", "", "2.0.16"),
        "oracle/主备/19.3.0": ("oracle", "主备", "19.3.0"),
        "hive/集群版": ("hive", "集群版", ""),
        "kafka/Zookeeper模式/2.8.2": ("kafka", "Zookeeper模式", "2.8.2"),
        "installer-v2.3.73": ("installer", "", "v2.3.73"),
        "bootstrapper-v2.3.73": ("bootstrapper", "", "v2.3.73"),
        "click-v2.3.73-beta.1": ("click", "", "v2.3.73-beta.1"),
        "oracle": ("oracle", "", ""),
        "victoria_metrics/1.0.0": ("victoria_metrics", "", "1.0.0"),
        "oceanbase/1F/4.4.2-BP3": ("oceanbase", "1F", "4.4.2-BP3"),
        "vastbase/单机/3.0.9-2": ("vastbase", "单机", "3.0.9-2"),
        "doris/disaggregated/4.1.4-1": ("doris", "disaggregated", "4.1.4-1"),
        "milvus/分布式2.6/2.6.17": ("milvus", "分布式2.6", "2.6.17"),
        "oceanbase/1F/4.4.2-BP3/4.2.1-BP7-Hotfix2": (
            "oceanbase", "1F", "4.4.2-BP3/4.2.1-BP7-Hotfix2",
        ),
    }
    for raw, expected in cases.items():
        got = _split_test_version(raw)
        assert got == expected, (raw, got)
    print("ok")


def _md_col(content, weight):
    return {
        "tag": "column",
        "width": "weighted",
        "weight": weight,
        "vertical_align": "top",
        "elements": [{
            "tag": "markdown",
            "content": content,
            "text_align": "center",
        }],
    }


def send_installer_message(url_v, result_v, title_v, version_column=False):
    print("send message")
    version_header = "**Version**" if version_column else "**K8s Version**"
    parsed = []
    if result_v:
        for results in result_v.split("##"):
            if not results:
                continue
            ret = results.split("|")
            status = colorize_status(ret[2])
            if version_column:
                test_type, mode, version_cell = _split_test_version(ret[1])
            else:
                test_type, mode, version_cell = ret[1], "", ret[0]
            if mode:
                if "[PASSED]" in ret[2]:
                    mode = "<font color='green'>" + mode + "</font>"
                elif "[FAILED]" in ret[2]:
                    mode = "<font color='red'>" + mode + "</font>"
                elif "[SKIPPED]" in ret[2]:
                    mode = "<font color='grey'>" + mode + "</font>"
            parsed.append((test_type, mode, version_cell, status, ret[-1]))
    show_mode = version_column and any(mode for _name, mode, _version, _status, _url in parsed)

    def row(cells, background):
        return {
            "tag": "column_set",
            "flex_mode": "none",
            "background_style": background,
            "columns": [_md_col(content, weight) for content, weight in cells],
        }

    header = [("**Test Type**", 2), (version_header, 1), ("**Test Result**", 1)]
    if show_mode:
        header.insert(1, ("**Mode**", 2))
    json_results = [row(header, "grey")]
    for test_type, mode, version_cell, status, url in parsed:
        cells = [
            ("<a href='" + url + "'>" + test_type + "</a>", 2),
            ("<font color='orange'>" + version_cell + "</font>", 1),
            (status, 1),
        ]
        if show_mode:
            cells.insert(1, (mode, 2))
        json_results.append(row(cells, "default"))

    card = json.dumps({
        "header": {
            "template": "blue",
            "title": {
                "tag": "plain_text",
                "content": title_v
            }
        },
        "elements": json_results
    })
    body = json.dumps({"msg_type": "interactive", "card": card})
    headers = {"Content-Type": "application/json"}
    res = requests.post(url=url_v, data=body, headers=headers)
    print(res.text)


def send_ginkgo_message(url_v, result_v, title_v):
    print("send message")
    json_results = []
    json_ret = {
        "tag": "column_set",
        "flex_mode": "none",
        "background_style": "grey",
        "columns": [
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Test Type**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 2,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Test Result**",
                        "text_align": "center"
                    }
                ]
            }
        ]
    }
    json_results.append(json_ret)

    if result_v:
        result_array = result_v.split("##")
        for results in result_array:
            if results:
                ret = results.split("|")
                if len(ret) < 2:
                    continue
                if "FAIL! --" in results or "SUCCESS! --" in results:
                    ret_4 = colorize_ginkgo_status(ret)
                else:
                    ret_4 = colorize_status(ret[1])
                json_ret = {
                    "tag": "column_set",
                    "flex_mode": "none",
                    "background_style": "default",
                    "columns": [
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "top",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<a href='" + ret[-1] + "'>" + ret[0] + "</a>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 2,
                            "vertical_align": "top",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": ret_4,
                                    "text_align": "center"
                                }
                            ]
                        }
                    ],
                }
                json_results.append(json_ret)

    card = json.dumps({
        "header": {
            "template": "blue",
            "title": {
                "tag": "plain_text",
                "content": title_v
            }
        },
        "elements": json_results
    })
    body = json.dumps({"msg_type": "interactive", "card": card})
    headers = {"Content-Type": "application/json"}
    res = requests.post(url=url_v, data=body, headers=headers)
    print(res.text)


def send_summary_message(url_v, result_v, title_v):
    print("send report message")
    json_results = []
    json_ret = {
        "tag": "column_set",
        "flex_mode": "none",
        "background_style": "grey",
        "columns": [
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**API Type**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Total**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Covered**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Coverage**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Deprecated**",
                        "text_align": "center"
                    }
                ]
            },
        ]
    }
    json_results.append(json_ret)
    if result_v:
        result_array = result_v.split("##")
        for results in result_array:
            if results:
                ret = results.split("|")
                json_ret = {
                    "tag": "column_set",
                    "flex_mode": "none",
                    "background_style": "default",
                    "columns": [
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<a href='" + ret[5] + "'>" + ret[0] + "</a>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<font color='orange'>" + ret[1] + "</font>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<font color='green'>" + ret[2] + "</font>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<font color='red'>" + ret[3] + "</font>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<font color='gray'>" + ret[4] + "</font>",
                                    "text_align": "center"
                                }
                            ]
                        }
                    ],
                }
                json_results.append(json_ret)

    card = json.dumps({
        "header": {
            "template": "orange",
            "title": {
                "tag": "plain_text",
                "content": title_v
            }
        },
        "elements": json_results
    })
    body = json.dumps({"msg_type": "interactive", "card": card})
    headers = {"Content-Type": "application/json"}
    res = requests.post(url=url_v, data=body, headers=headers)
    print(res.text)


def send_engine_summary_message(url_v, result_v, title_v):
    print("send report message")
    json_results = []
    json_ret = {
        "tag": "column_set",
        "flex_mode": "none",
        "background_style": "grey",
        "columns": [
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Engine**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Mode**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Version**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Operations**",
                        "text_align": "center"
                    }
                ]
            },
        ]
    }
    json_results.append(json_ret)
    if result_v:
        result_array = result_v.split("##")
        for results in result_array:
            if results:
                summary_color = "red"
                if "(100.0%)" in results:
                    summary_color = "green"

                ret = results.split("|")
                json_ret = {
                    "tag": "column_set",
                    "flex_mode": "none",
                    "background_style": "default",
                    "columns": [
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<a href='" + ret[5] + "'>" + ret[0] + "</a>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<font color='" + summary_color + "'>" + ret[1] + "</font>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<font color='" + summary_color + "'>" + ret[2] + "</font>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<a href='" + ret[5] + "'>" + ret[3] + "</a>",
                                    "text_align": "center"
                                }
                            ]
                        }
                    ],
                }
                json_results.append(json_ret)

    card = json.dumps({
        "header": {
            "template": "orange",
            "title": {
                "tag": "plain_text",
                "content": title_v
            }
        },
        "elements": json_results
    })
    body = json.dumps({"msg_type": "interactive", "card": card})
    headers = {"Content-Type": "application/json"}
    res = requests.post(url=url_v, data=body, headers=headers)
    print(res.text)


def send_engine_summary_message2(url_v, result_v, title_v):
    print("send report message")
    json_results = []
    json_ret = {
        "tag": "column_set",
        "flex_mode": "none",
        "background_style": "grey",
        "columns": [
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Engine**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Mode**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Version**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Operations**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Fail Ops**",
                        "text_align": "center"
                    }
                ]
            },
        ]
    }
    json_results.append(json_ret)
    if result_v:
        result_array = result_v.split("##")
        for results in result_array:
            if results:
                summary_color = "red"
                if "(100.0%)" in results:
                    summary_color = "green"

                ret = results.split("|")
                json_ret = {
                    "tag": "column_set",
                    "flex_mode": "none",
                    "background_style": "default",
                    "columns": [
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<a href='" + ret[6] + "'>" + ret[0] + "</a>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<font color='" + summary_color + "'>" + ret[1] + "</font>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<font color='" + summary_color + "'>" + ret[2] + "</font>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<a href='" + ret[6] + "'>" + ret[3] + "</a>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<font color='red'>" + ret[4] + "</font>",
                                    "text_align": "center"
                                }
                            ]
                        },
                    ],
                }
                json_results.append(json_ret)

    card = json.dumps({
        "header": {
            "template": "orange",
            "title": {
                "tag": "plain_text",
                "content": title_v
            }
        },
        "elements": json_results
    })
    body = json.dumps({"msg_type": "interactive", "card": card})
    headers = {"Content-Type": "application/json"}
    res = requests.post(url=url_v, data=body, headers=headers)
    print(res.text)


def send_trivy_scan_message(url_v, result_v, title_v):
    print("send report message")
    json_results = []
    json_ret = {
        "tag": "column_set",
        "flex_mode": "none",
        "background_style": "grey",
        "columns": [
            {
                "tag": "column",
                "width": "weighted",
                "weight": 2,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Item**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 5,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Image**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Critical**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**High**",
                        "text_align": "center"
                    }
                ]
            },
        ]
    }
    json_results.append(json_ret)
    if result_v:
        result_array = result_v.split("##")
        item_name = ""
        for results in result_array:
            if results:
                ret = results.split("|")
                item_name_tmp = ret[0]
                if item_name == "" or item_name != item_name_tmp:
                    item_name = item_name_tmp
                else:
                    item_name_tmp = " "

                critical_color = "red"
                if ret[2] == "0":
                    critical_color = "green"

                high_color = "red"
                if ret[3] == "0":
                    high_color = "green"

                image_color = "orange"
                if ret[2] == "0" and ret[3] == "0":
                    image_color = "green"

                json_ret = {
                    "tag": "column_set",
                    "flex_mode": "none",
                    "background_style": "default",
                    "columns": [
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 2,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<a href='" + ret[4] + "'>" + item_name_tmp + "</a>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 5,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<font color='" + image_color + "'>" + ret[1] + "</font>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<font color='" + critical_color + "'>" + ret[2] + "</font>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<font color='" + high_color + "'>" + ret[3] + "</a>",
                                    "text_align": "center"
                                }
                            ]
                        }
                    ],
                }
                json_results.append(json_ret)

    card = json.dumps({
        "header": {
            "template": "orange",
            "title": {
                "tag": "plain_text",
                "content": title_v
            }
        },
        "elements": json_results
    })
    body = json.dumps({"msg_type": "interactive", "card": card})
    headers = {"Content-Type": "application/json"}
    res = requests.post(url=url_v, data=body, headers=headers)
    print(res.text)


def send_check_addon_version_message(url_v, result_v, title_v):
    print("send report message")
    json_results = []
    json_ret = {
        "tag": "column_set",
        "flex_mode": "none",
        "background_style": "grey",
        "columns": [
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Addon**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 4,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Image**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Comm.**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Ent.**",
                        "text_align": "center"
                    }
                ]
            },
        ]
    }
    json_results.append(json_ret)
    if result_v:
        result_array = result_v.split("##")
        item_name = ""
        for results in result_array:
            if results:
                ret = results.split("|")
                item_name_tmp = ret[0]
                if item_name == "" or item_name != item_name_tmp:
                    item_name = item_name_tmp
                else:
                    item_name_tmp = " "

                critical_color = "red"
                if ret[2] == "T":
                    critical_color = "green"

                high_color = "red"
                if ret[3] == "T":
                    high_color = "green"

                image_color = "red"
                if ret[2] == "T" or ret[3] == "T":
                    image_color = "green"

                json_ret = {
                    "tag": "column_set",
                    "flex_mode": "none",
                    "background_style": "default",
                    "columns": [
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<a href='" + ret[4] + "'>" + item_name_tmp + "</a>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 4,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<font color='" + image_color + "'>" + ret[1] + "</font>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<font color='" + critical_color + "'>" + ret[2] + "</font>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<font color='" + high_color + "'>" + ret[3] + "</a>",
                                    "text_align": "center"
                                }
                            ]
                        }
                    ],
                }
                json_results.append(json_ret)

    card = json.dumps({
        "header": {
            "template": "orange",
            "title": {
                "tag": "plain_text",
                "content": title_v
            }
        },
        "elements": json_results
    })
    body = json.dumps({"msg_type": "interactive", "card": card})
    headers = {"Content-Type": "application/json"}
    res = requests.post(url=url_v, data=body, headers=headers)
    print(res.text)


def _natural_name_key(item):
    name = item.split("|", 1)[0]
    # Put install-kubeblocks at the top, then natural sort for the rest
    priority = 0 if name.lower().startswith("install-kubeblocks") else 1
    return (priority, re.sub(r'(\d+)', lambda m: m.group(1).zfill(8), name).lower())


def send_kbcli_file(url, path, title):
    with open(path, encoding='utf-8') as source:
        result = source.read().strip()
    if result:
        send_kbcli_message(url, result, title, matrix=True)


def _send_kbcli_pages(url, title, header, rows):
    pages = [[]]
    for row in rows:
        candidate = _serialize_feishu_card(f'{title} [999/999]', [header, *pages[-1], row])
        if pages[-1] and _body_size(candidate) > FEISHU_TARGET_BYTES:
            pages.append([])
        pages[-1].append(row)
    for index, page in enumerate(pages, 1):
        page_title = title if len(pages) == 1 else f'{title} [{index}/{len(pages)}]'
        _post_feishu_body(url, _serialize_feishu_card(page_title, [header, *page]))


def _github_run_url():
    server = os.getenv('GITHUB_SERVER_URL', 'https://github.com').rstrip('/')
    repo = os.getenv('GITHUB_REPOSITORY', '')
    run_id = os.getenv('GITHUB_RUN_ID', '')
    if (re.fullmatch(r'https?://[\w.:-]+', server) and
            re.fullmatch(r'[\w.-]+/[\w.-]+', repo) and run_id.isdigit()):
        return f'{server}/{repo}/actions/runs/{run_id}'
    return ''


def send_kbcli_message(url_v, result_v, title_v, matrix=False):
    print("send message")
    run_url = _github_run_url() if matrix else ''
    json_results = []
    json_ret = {
        "tag": "column_set",
        "flex_mode": "none",
        "background_style": "grey",
        "columns": [
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": f"**Type**\n<a href='{run_url}'>查看运行</a>" if run_url else "**Type**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Pass|Fail|Skip**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Version**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Mode**",
                        "text_align": "center"
                    }
                ]
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "**Failed Ops**",
                        "text_align": "center"
                    }
                ]
            }
        ]
    }
    json_results.append(json_ret)

    if result_v:
        result_array = [r for r in result_v.split('##') if r]
        if not matrix:
            result_array.sort(key=_natural_name_key)
        for results in result_array:
            if results:
                ret = results.split('|')
                if len(ret) < 8:
                    ret = ret[:2] + [''] * 6 + ret[2:3]
                ret.extend([''] * (9 - len(ret)))
                summary_color = 'green' if '[PASSED]' in ret[1] else 'red'
                label = ret[0]
                if re.fullmatch(r"https?://[^\s'\"<>]+", ret[8]):
                    label = "<a href='" + ret[8] + "'>" + label + "</a>"
                else:
                    if '日志链接异常' in ret[7]:
                        label += '（日志链接异常）'
                        ret[7] = ret[7].replace('日志链接异常', '').strip()
                    if run_url and ret[1] != '[BLOCKED]':
                        label = f"<a href='{run_url}'>{label}</a>"

                if ret[4] == "":
                    result_status = "<font color='" + summary_color + "'>" + ret[1] + "</font>"
                else:
                    result_status = "<font color='" + summary_color + "'>" + ret[4] + " | " + ret[5] + " | " + ret[6] + "</font>"

                json_ret = {
                    "tag": "column_set",
                    "flex_mode": "none",
                    "background_style": "default",
                    "columns": [
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "top",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": label,
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "top",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": result_status,
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "top",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<font color='" + summary_color + "'>" + ret[2] + "</font>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "top",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<font color='" + summary_color + "'>" + ret[3] + "</font>",
                                    "text_align": "center"
                                }
                            ]
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "top",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": "<font color='" + summary_color + "'>" + ret[7] + "</font>",
                                    "text_align": "center"
                                }
                            ]
                        }
                    ],
                }
                json_results.append(json_ret)

    if matrix:
        return _send_kbcli_pages(url_v, title_v, json_results[0], json_results[1:])

    card = json.dumps({
        "header": {
            "template": "blue",
            "title": {
                "tag": "plain_text",
                "content": title_v
            }
        },
        "elements": json_results
    })
    body = json.dumps({"msg_type": "interactive", "card": card})
    headers = {"Content-Type": "application/json"}
    res = requests.post(url=url_v, data=body, headers=headers)
    print(res.text)


_CLICK_MODE_ORDER = {
    "default": 0,
    "standalone": 1,
    "single-node": 2,
    "singlenode": 3,
    "single": 4,
    "replication": 5,
    "cluster": 6,
    "clustermode": 7,
    "triple": 8,
    "realtime-replication": 9,
    "replicaset": 10,
    "master-slave": 11,
    "dledger": 12,
    "combined": 13,
    "withzookeeper": 14,
    "zookeeper模式": 15,
    "distribution": 16,
    "distributed": 17,
    "distributed-2-6": 18,
    "aggregated": 19,
    "disaggregated": 20,
    "integrated": 21,
    "shared-data": 22,
    "standard": 23,
    "pulsar-enhanced-with-kb-zk": 24,
    "vm-single": 25,
}
_CLICK_MODE_ALIASES = {
    "主备": "replication", "单机": "standalone", "默认": "default", "集群版": "cluster",
    "单机版": "single-node", "集群": "cluster", "高可用集群": "cluster",
    "组合": "combined", "分布式2.6": "distributed-2-6", "分布式(2.6+)": "distributed-2-6",
    "实时主备": "realtime-replication", "存算一体": "aggregated", "存算分离": "disaggregated",
    "简单可扩展": "standard", "单节点": "single", "三节点": "triple",
    "主从模式": "master-slave", "分布式": "distributed",
}


def _click_natural_key(value):
    return tuple(
        int(part) if part.isdigit() else part.casefold()
        for part in re.split(r"(\d+)", str(value))
        if part
    )


def _click_mode_key(mode):
    normalized = _CLICK_MODE_ALIASES.get(mode, mode).casefold()
    return (_CLICK_MODE_ORDER.get(normalized, len(_CLICK_MODE_ORDER)), _click_natural_key(mode))


_CLICK_STATUS_PRIORITY = {"[PASSED]": 0, "[SKIPPED]": 1, "[FAILED]": 2}
_CLICK_STATUS_LABEL = {"[PASSED]": "Passed", "[SKIPPED]": "Skipped", "[FAILED]": "Failed"}


def _click_row_status(fields):
    """Status lives in the last field for detailed rows and field[1] for compact ones."""
    for candidate in (fields[7] if len(fields) > 7 else "", fields[1] if len(fields) > 1 else ""):
        if candidate in _CLICK_STATUS_PRIORITY:
            return candidate
    return ""


def _click_row_sort_key(fields):
    return (
        _CLICK_STATUS_PRIORITY.get(_click_row_status(fields), 3),
        _click_natural_key(fields[0]),
        _click_mode_key(fields[5]),
        _click_natural_key(fields[4]),
        "|".join(fields),
    )


def send_installer_full_message(url_v, result_v, title_v):
    """Send every Click result row, split into Passed / Skipped / Failed cards."""
    print("send full installer message")
    parsed_rows = []
    for raw in result_v.split("##"):
        fields = raw.split("|")
        if len(fields) < 2:
            continue
        # Compact click rows still work if detailed pod logs are unavailable.
        # Accepted shapes: engine|[STATUS] (legacy) or engine|label|[STATUS]
        # where label is engine/mode/version. Installer summary rows such as
        # installer-test-vke|vke|installer-v2.3.90|[PASSED] end with a version,
        # not a bracketed status, so they keep the detailed-row path.
        tail = fields[-1].strip()
        # Compact click rows have at most 3 pipe-separated fields; installer
        # summary rows (installer-test-vke|vke|installer-v2.3.90|[PASSED]) have
        # 4 and keep the detailed-row path.
        is_compact = tail in _CLICK_STATUS_PRIORITY and len(fields) <= 3
        if is_compact:
            status = fields[-1].strip()
            label = fields[-2].strip() if len(fields) >= 3 else fields[0]
            engine, mode, version = _split_test_version(label)
            fail_count = 1 if "[FAILED]" in status else 0
            passed = 1 if status == "[PASSED]" else 0
            skipped = 1 if status == "[SKIPPED]" else 0
            case_cell = "UI点击/删除操作失败 (详见报告)" if fail_count else "-"
            fields = [engine, str(passed), str(fail_count), str(skipped), version, mode, case_cell, status, ""]
        fields.extend([""] * (9 - len(fields)))
        parsed_rows.append(fields)
    parsed_rows.sort(key=_click_row_sort_key)

    # Push Passed first, then Skipped, then Failed; unrecognized rows (e.g.
    # installer summary lines) keep their original order in a final card.
    partitions = {"[PASSED]": [], "[SKIPPED]": [], "[FAILED]": [], "": []}
    for fields in parsed_rows:
        status = fields[7] if fields[7] in _CLICK_STATUS_PRIORITY else ""
        partitions.setdefault(status, []).append(fields)
    active = [s for s in ("[PASSED]", "[SKIPPED]", "[FAILED]", "") if partitions.get(s)]
    for status in active:
        rows = partitions.get(status) or []
        if not rows:
            continue
        # Add the status suffix only when rows are actually mixed; a homogeneous
        # card (the common case now that the workflow pre-partitions) keeps the
        # original title unchanged.
        suffix = f" {_CLICK_STATUS_LABEL[status]}" if len(active) > 1 and status in _CLICK_STATUS_LABEL else ""
        _send_grouped_full_rows(url_v, rows, f"{title_v}{suffix}")


def _send_grouped_full_rows(url_v, rows, title_v):
    """Paginate complete Click groups without dropping passed/skipped modes."""
    pages = []
    page = []
    for fields in rows:
        candidate = [*page, fields]
        body = _serialize_feishu_card(
            title_v,
            [_full_click_header(), *[_full_click_row(item) for item in candidate]],
        )
        if page and _body_size(body) > FEISHU_TARGET_BYTES:
            pages.append(page)
            page = [fields]
        else:
            page = candidate
    if page:
        pages.append(page)

    for index, page_rows in enumerate(pages, 1):
        page_title = title_v if len(pages) == 1 else f"{title_v} [{index}/{len(pages)}]"
        body = _serialize_feishu_card(
            page_title,
            [_full_click_header(), *[_full_click_row(item) for item in page_rows]],
        )
        size = _body_size(body)
        if size > FEISHU_HARD_LIMIT_BYTES:
            raise FeishuSizeError(
                f"Feishu page {index}/{len(pages)} is {size} bytes after pagination"
            )
        _post_feishu_body(url_v, body)
        if index < len(pages):
            time.sleep(0.4)


def _full_click_header():
    header = [
        ("**Type**", 2),
        ("**Pass|Fail|Skip**", 3),
        ("**Version**", 2),
        ("**Mode**", 2),
        ("**First Failed Case**", 2),
        ("**Result**", 2),
    ]
    return {
        "tag": "column_set",
        "flex_mode": "none",
        "background_style": "grey",
        "columns": [_md_col(content, weight) for content, weight in header],
    }


def _full_click_row(fields):
    status = fields[7]
    color = "green" if "[PASSED]" in status else "red" if "[FAILED]" in status else "grey"
    url = fields[8]
    safe_url = url.replace("'", "%27").replace('"', "%22").replace("<", "%3C").replace(">", "%3E")
    type_cell = f"<a href='{safe_url}'>{fields[0]}</a>" if safe_url else fields[0]
    count_cell = f"<font color='green'>{fields[1]}</font> | " \
        f"<font color='red'>{fields[2]}</font> | " \
        f"<font color='grey'>{fields[3]}</font>"
    case_cell = fields[6] if fields[6] != "-" and fields[6] != "UI点击/基准测试/一致性失败 (详见报告)" else ""
    if len(case_cell) > 45:
        case_cell = case_cell[:42] + "..."
    if not case_cell and fields[2].isdigit() and int(fields[2]) > 0:
        case_cell = "UI点击失败/基准测试异常 (详见报告)"
    return {
        "tag": "column_set",
        "flex_mode": "none",
        "background_style": "default",
        "columns": [
            _md_col(type_cell, 2),
            _md_col(count_cell, 3),
            _md_col(f"<font color='{color}'>{fields[4]}</font>", 2),
            _md_col(f"<font color='{color}'>{fields[5]}</font>", 2),
            _md_col(f"<font color='red'>{case_cell}</font>", 2),
            _md_col(f"<font color='{color}'>{status}</font>", 2),
        ],
    }


FEISHU_HARD_LIMIT_BYTES = 30_000
FEISHU_TARGET_BYTES = int(os.getenv("FEISHU_TARGET_BYTES", "27000"))
FEISHU_MAX_RETRIES = int(os.getenv("FEISHU_MAX_RETRIES", "3"))


class FeishuSizeError(RuntimeError):
    pass


def _playwright_col(content, weight=1):
    return {
        "tag": "column", "width": "weighted", "weight": weight,
        "vertical_align": "top",
        "elements": [{
            "tag": "markdown", "content": content, "text_align": "center"
        }],
    }


def _playwright_header():
    return {
        "tag": "column_set", "flex_mode": "none",
        "background_style": "grey",
        "columns": [
            _playwright_col("**Engine**", 1),
            _playwright_col("**Test Spec**", 2),
            _playwright_col("**Exec / Effective**", 1),
            _playwright_col("**Fail Ops**", 1),
            _playwright_col("**Report**", 1),
        ],
    }


def _serialize_feishu_card(title, elements):
    # Keep the existing webhook schema (card is a JSON string), but avoid
    # whitespace and ASCII escaping because the 30KB limit applies to body bytes.
    card = json.dumps({
        "header": {
            "template": "blue",
            "title": {"tag": "plain_text", "content": title},
        },
        "elements": elements,
    }, ensure_ascii=False, separators=(",", ":"))
    return json.dumps(
        {"msg_type": "interactive", "card": card},
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _body_size(body):
    return len(body.encode("utf-8"))


def _response_error(response):
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    code = payload.get("code", payload.get("StatusCode", 0))
    message = str(
        payload.get("msg")
        or payload.get("StatusMessage")
        or response.text
        or ""
    )
    if response.status_code >= 400:
        return message or f"HTTP {response.status_code}"
    if code not in (0, "0", None):
        return message or f"Feishu code={code}"
    return ""


def _post_feishu_body(url, body):
    if _body_size(body) >= FEISHU_HARD_LIMIT_BYTES:
        raise FeishuSizeError(
            f"Feishu body is {_body_size(body)} bytes, exceeding 30KB"
        )
    for attempt in range(1, FEISHU_MAX_RETRIES + 1):
        response = requests.post(
            url=url,
            data=body.encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
            timeout=20,
        )
        error = _response_error(response)
        if not error:
            print(response.text)
            return
        if "size limit" in error.lower() or "30kb" in error.lower():
            raise FeishuSizeError(error)
        retryable = response.status_code == 429 or "rate" in error.lower()
        if retryable and attempt < FEISHU_MAX_RETRIES:
            time.sleep(2 ** (attempt - 1))
            continue
        raise RuntimeError(f"Feishu webhook failed: {error}")


def _is_report_url(value):
    return value.startswith(("http://", "https://", "oss://"))


def _is_job_url(value):
    return "github.com" in value or "/actions/runs/" in value


def _safe_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _playwright_row(engine, spec, rate, status, fail_ops, report_url, job_url):
    color = "red" if status == "FAILED" else (
        "orange" if status == "BROKEN" else "green"
    )
    engine_content = (
        f"<a href='{job_url}'>{engine}</a>" if job_url else engine
    )
    report_content = (
        f"<a href='{report_url}'>Report</a>" if report_url else ""
    )
    fail_content = ""
    if fail_ops:
        # A single row must never monopolize a page.
        fail_content = (
            f"<font color='red'>{str(fail_ops)[:500]}</font>"
        )
    return {
        "tag": "column_set", "flex_mode": "none",
        "columns": [
            _playwright_col(engine_content, 1),
            _playwright_col(
                f"<font color='{color}'>{str(spec)[:300]}</font>", 2
            ),
            _playwright_col(
                f"<font color='{color}'>{str(rate)[:80]}</font>", 1
            ),
            _playwright_col(fail_content, 1),
            _playwright_col(report_content, 1),
        ],
    }


def _parse_playwright_rows(result_v, job_url_v=""):
    rows = []
    stripped = result_v.lstrip("###")
    if not stripped:
        return rows

    if "@@@" in stripped:
        blocks = stripped.split("###")
        i = 0
        while i < len(blocks):
            if not blocks[i]:
                i += 1
                continue
            if i + 1 >= len(blocks):
                break
            engine = blocks[i]
            pass_rate = blocks[i + 1]
            i += 2
            job_url = job_url_v or ""
            report_url = ""
            rest = ""
            url_segments = []
            if "@@@" in pass_rate:
                pass_rate, rest = pass_rate.split("@@@", 1)
            else:
                while i < len(blocks):
                    segment = blocks[i]
                    i += 1
                    if "@@@" in segment:
                        prefix, rest = segment.split("@@@", 1)
                        if prefix:
                            url_segments.append(prefix)
                        break
                    url_segments.append(segment)
            for segment in url_segments:
                if _is_job_url(segment):
                    job_url = segment
                elif _is_report_url(segment):
                    report_url = segment
            parts = rest.split("@@@") if rest else ["", ""]
            specs_block = parts[0] if parts else ""
            fail_ops = parts[1] if len(parts) > 1 else ""
            for pair in specs_block.split("##"):
                if not pair:
                    continue
                values = pair.split("|")
                if len(values) < 8:
                    continue
                row_engine, spec, row_rate, status = values[:4]
                fail = values[5]
                broken = _safe_int(values[7])
                blocked = _safe_int(values[8]) if len(values) > 8 else 0
                unsupported = _safe_int(values[9]) if len(values) > 9 else 0
                not_reached = _safe_int(values[10]) if len(values) > 10 else 0
                issue_parts = []
                if _safe_int(fail) > 0 and fail_ops:
                    issue_parts.append(fail_ops)
                if broken:
                    issue_parts.append(f"Broken {broken}")
                if blocked:
                    issue_parts.append(f"Blocked {blocked}")
                if not_reached:
                    issue_parts.append(f"Not reached {not_reached}")
                if unsupported and status != "PASSED":
                    issue_parts.append(f"Unsupported {unsupported}")
                rows.append(_playwright_row(
                    engine=row_engine or engine,
                    spec=spec,
                    rate=row_rate or pass_rate,
                    status=status,
                    fail_ops=" · ".join(issue_parts),
                    report_url=report_url,
                    job_url=job_url,
                ))
    else:
        parts = stripped.split("###")
        if len(parts) % 3 == 0:
            for engine, job_url, specs_block in zip(
                parts[0::3], parts[1::3], parts[2::3]
            ):
                for pair in specs_block.split("##"):
                    if not pair:
                        continue
                    values = pair.split("|", 1)
                    if len(values) != 2:
                        continue
                    spec, test_result = values
                    status = (
                        "FAILED"
                        if "ERROR" in test_result or "FAILED" in test_result
                        else "PASSED"
                    )
                    rows.append(_playwright_row(
                        engine=engine,
                        spec=spec,
                        rate="",
                        status=status,
                        fail_ops=test_result if status == "FAILED" else "",
                        report_url="",
                        job_url=job_url,
                    ))
    return rows


def _paginate_playwright_rows(rows, title, target_bytes=None):
    if target_bytes is None:
        target_bytes = FEISHU_TARGET_BYTES
    pages = []
    current = []
    for row in rows:
        candidate = current + [row]
        candidate_body = _serialize_feishu_card(
            f"{title} [999/999]",
            [_playwright_header(), *candidate],
        )
        if current and _body_size(candidate_body) > target_bytes:
            pages.append(current)
            current = [row]
        else:
            current = candidate
    if current or not pages:
        pages.append(current)
    return pages


def send_playwright_message(url_v, result_v, title_v, job_url_v="", failed=False):
    print("send playwright message")
    rows = _parse_playwright_rows(result_v, job_url_v)
    if not rows:
        rows = [_playwright_row(
            engine="workflow",
            spec="run",
            rate="0.0% / 0.0%",
            status="BROKEN",
            fail_ops="No structured test result was collected",
            report_url="",
            job_url=job_url_v,
        )]
    pages = _paginate_playwright_rows(rows, title_v)
    total = len(pages)
    def send_page(page_rows, page_title):
        body = _serialize_feishu_card(
            page_title,
            [_playwright_header(), *page_rows],
        )
        size = _body_size(body)
        if size >= FEISHU_HARD_LIMIT_BYTES:
            raise FeishuSizeError(
                f"Feishu page is {size} bytes after pagination"
            )
        try:
            _post_feishu_body(url_v, body)
            return 1
        except FeishuSizeError:
            if len(page_rows) <= 1:
                raise
            midpoint = len(page_rows) // 2
            sent = send_page(page_rows[:midpoint], f"{page_title} [a/2]")
            time.sleep(0.4)
            return sent + send_page(
                page_rows[midpoint:],
                f"{page_title} [b/2]",
            )

    for index, page_rows in enumerate(pages, start=1):
        page_title = title_v if total == 1 else f"{title_v} [{index}/{total}]"
        body = _serialize_feishu_card(
            page_title,
            [_playwright_header(), *page_rows],
        )
        size = _body_size(body)
        if size >= FEISHU_HARD_LIMIT_BYTES:
            raise FeishuSizeError(
                f"Feishu page {index}/{total} is {size} bytes after pagination"
            )
        print(f"send Feishu page {index}/{total}, bytes={size}")
        send_page(page_rows, page_title)
        if index < total:
            time.sleep(0.4)

def parse_result(result_v):
    print(result_v)
    parts = result_v.split('|')
    test_type = parts[0].strip()
    passed = parts[1].strip()
    failed = parts[2].strip()
    pending = parts[3].strip()
    skipped = parts[4].strip()
    return test_type, passed, failed, pending, skipped


if __name__ == '__main__':
    import sys
    if "--check" in sys.argv:
        _check_installer_version_split()
        raise SystemExit(0)
    args = parse_cli_args()
    title = args.title
    result = args.result
    url = args.url
    job_url = args.job_url
    send_type = args.send_type
    if send_type == "performance":
        send_performance_message(url, result, title, job_url)
    elif send_type == "report":
        send_report_message(url, result, title)
    elif send_type == "e2e":
        send_e2e_message(url, result, title)
    elif send_type == "installer":
        send_installer_message(url, result, title)
    elif send_type == "installer-version":
        send_installer_message(url, result, title, version_column=True)
    elif send_type == "installer-full":
        send_installer_full_message(url, result, title)
    elif send_type == "ginkgo":
        send_ginkgo_message(url, result, title)
    elif send_type == "summary":
        send_summary_message(url, result, title)
    elif send_type == "engine-summary":
        send_engine_summary_message(url, result, title)
    elif send_type == "engine-summary2":
        send_engine_summary_message2(url, result, title)
    elif send_type == "trivy":
        send_trivy_scan_message(url, result, title)
    elif send_type == "check-addon-version":
        send_check_addon_version_message(url, result, title)
    elif send_type == "kbcli":
        if args.result_file:
            send_kbcli_file(url, args.result_file, title)
        else:
            send_kbcli_message(url, result, title)
    elif send_type == "playwright":
        send_playwright_message(url, result, title, job_url)
    else:
        send_message(url, result, title)
