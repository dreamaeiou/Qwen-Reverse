import requests
import sys

cookies = {
    'serviceToken': '', #必填
    'xiaomichatbot_ph': '', #必填
    'userId': '', #必填
}

headers = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:149.0) Gecko/20100101 Firefox/149.0',
    'Accept': '*/*',
    'Accept-Language': 'system',
    'Accept-Encoding': 'gzip, deflate, br, zstd',
    'Referer': 'https://aistudio.xiaomimimo.com/',
    'x-timeZone': 'Asia/Shanghai',
    'Content-Type': 'application/json',
    'Origin': 'https://aistudio.xiaomimimo.com',
    'Connection': 'keep-alive',
    'Sec-Fetch-Dest': 'empty',
    'Sec-Fetch-Mode': 'cors',
    'Sec-Fetch-Site': 'same-origin',
    'Priority': 'u=4',
}

params = {
    'xiaomichatbot_ph': '', #必填
}

json_data = {
    'msgId': '', #必填
    'conversationId': '', #必填
    'query': '1',
    'isEditedQuery': False,
    'modelConfig': {
        'enableThinking': False,
        'webSearchStatus': 'disabled',
        'model': 'mimo-v2-pro',
    },
    'multiMedias': [],
}

response = requests.post(
    'https://aistudio.xiaomimimo.com/open-apis/bot/chat',
    params=params,
    cookies=cookies,
    headers=headers,
    json=json_data,
    stream=True,
)

try:
    for line in response.iter_lines(decode_unicode=True):
        if line:
            print(line, flush=True)
except KeyboardInterrupt:
    print("\n中断...", file=sys.stderr)
finally:
    response.close()
