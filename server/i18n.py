"""服务端给用户看的消息（报错等）的多语言文案。前端每个请求都带 X-QTBS-Lang 头。

引擎 / 数据层抛出的底层异常原文不翻译（作为 {e} 附在本地化的前缀后面）。
"""

LANGS = ("zh", "en", "ko", "ja", "ru", "ar")

MESSAGES = {
    "not_number": {"zh": "「{key}」不是有效数字", "en": "“{key}” is not a valid number", "ko": "「{key}」은(는) 올바른 숫자가 아닙니다",
                   "ja": "「{key}」は有効な数値ではありません", "ru": "«{key}» — некорректное число", "ar": "«{key}» ليس رقمًا صالحًا"},
    "bad_timeframe": {"zh": "不支持的周期：{tf}", "en": "Unsupported timeframe: {tf}", "ko": "지원하지 않는 주기: {tf}",
                      "ja": "対応していない足です：{tf}", "ru": "Неподдерживаемый таймфрейм: {tf}", "ar": "إطار زمني غير مدعوم: {tf}"},
    "replay_window_missing": {
        "zh": "原报告缺少可重放的输入窗口，或策略代码已更改。",
        "en": "The source report lacks a replayable input window, or the strategy code has changed.",
        "ja": "元のレポートに再実行可能な入力期間がないか、コードが変更されています。",
        "ko": "원본 보고서의 입력 구간을 재현할 수 없거나 전략 코드가 변경되었습니다.",
        "ru": "Исходный отчёт не содержит воспроизводимого периода или код стратегии изменён.",
        "ar": "لا يحتوي التقرير الأصلي على فترة قابلة لإعادة التشغيل، أو تغيّر رمز الاستراتيجية.",
    },
    "bad_date": {"zh": "日期格式不对：{d}（要 YYYY-MM-DD）", "en": "Invalid date: {d} (use YYYY-MM-DD)", "ko": "날짜 형식이 올바르지 않습니다: {d} (YYYY-MM-DD)",
                 "ja": "日付の形式が正しくありません：{d}（YYYY-MM-DD）", "ru": "Неверная дата: {d} (нужно YYYY-MM-DD)", "ar": "تاريخ غير صالح: {d} (استخدم YYYY-MM-DD)"},
    "start_too_early": {"zh": "开始日期不能早于 2017-01-01", "en": "Start date can't be before 2017-01-01", "ko": "시작일은 2017-01-01 이전일 수 없습니다",
                        "ja": "開始日は 2017-01-01 より前にできません", "ru": "Начало не может быть раньше 2017-01-01", "ar": "لا يمكن أن يسبق تاريخ البداية 2017-01-01"},
    "end_before_start": {"zh": "结束日期要晚于开始日期", "en": "End date must be after start date", "ko": "종료일이 시작일보다 늦어야 합니다",
                         "ja": "終了日は開始日より後にしてください", "ru": "Конец должен быть позже начала", "ar": "يجب أن تكون النهاية بعد البداية"},
    "cash_positive": {"zh": "初始资金必须大于 0", "en": "Initial capital must be above 0", "ko": "초기 자금은 0보다 커야 합니다",
                      "ja": "初期資金は 0 より大きくしてください", "ru": "Начальный капитал должен быть больше 0", "ar": "يجب أن يكون رأس المال الأولي أكبر من 0"},
    "leverage_int": {"zh": "杠杆必须是 0–200 的整数", "en": "Leverage must be a whole number from 0 to 200", "ko": "레버리지는 0~200의 정수여야 합니다",
                     "ja": "レバレッジは 0〜200 の整数にしてください", "ru": "Плечо — целое число от 0 до 200", "ar": "يجب أن تكون الرافعة عددًا صحيحًا من 0 إلى 200"},
    "position_range": {"zh": "仓位比例必须在 0–100% 之间", "en": "Position size must be between 0 and 100%", "ko": "포지션 비율은 0~100% 사이여야 합니다",
                       "ja": "ポジション比率は 0〜100% にしてください", "ru": "Размер позиции — от 0 до 100%", "ar": "يجب أن يكون حجم المركز بين 0 و100%"},
    "cost_negative": {"zh": "手续费和滑点不能为负", "en": "Fee and slippage can't be negative", "ko": "수수료와 슬리피지는 음수가 될 수 없습니다",
                      "ja": "手数料とスリッページは負にできません", "ru": "Комиссия и проскальзывание не могут быть отрицательными", "ar": "لا يمكن أن تكون الرسوم أو الانزلاق سالبة"},
    "empty_description": {"zh": "策略描述为空", "en": "The strategy description is empty", "ko": "전략 설명이 비어 있습니다",
                          "ja": "戦略の説明が空です", "ru": "Описание стратегии пустое", "ar": "وصف الاستراتيجية فارغ"},
    "empty_code": {"zh": "没有可回测的代码", "en": "There's no code to backtest", "ko": "백테스트할 코드가 없습니다",
                   "ja": "バックテストするコードがありません", "ru": "Нет кода для бэктеста", "ar": "لا يوجد كود لاختباره"},
    "generate_failed": {"zh": "代码生成失败：{e}", "en": "Code generation failed: {e}", "ko": "코드 생성 실패: {e}",
                        "ja": "コード生成に失敗しました：{e}", "ru": "Не удалось сгенерировать код: {e}", "ar": "فشل توليد الكود: {e}"},
    "too_few_bars": {"zh": "这段时间只有 {n} 根 K 线，至少要 100 根。把回测区间拉长，或者换一个更小的周期。",
                     "en": "Only {n} bars in this period; at least 100 are needed. Lengthen the period or use a shorter timeframe.",
                     "ko": "이 기간의 캔들은 {n}개뿐입니다. 최소 100개가 필요합니다. 기간을 늘리거나 더 짧은 주기를 쓰세요.",
                     "ja": "この期間のローソク足は {n} 本しかありません（最低 100 本必要）。期間を延ばすか、短い足を使ってください。",
                     "ru": "За этот период всего {n} свечей, нужно минимум 100. Увеличьте период или выберите меньший таймфрейм.",
                     "ar": "لا يوجد في هذه الفترة سوى {n} شمعة، والحد الأدنى 100. أطل الفترة أو استخدم إطارًا زمنيًا أقصر."},
    "backtest_failed": {"zh": "回测失败：{e}", "en": "Backtest failed: {e}", "ko": "백테스트 실패: {e}",
                        "ja": "バックテストに失敗しました：{e}", "ru": "Бэктест не удался: {e}", "ar": "فشل الاختبار: {e}"},
    "run_not_found": {"zh": "没有这条回测记录", "en": "Backtest record not found", "ko": "백테스트 기록이 없습니다",
                      "ja": "バックテスト記録が見つかりません", "ru": "Запись бэктеста не найдена", "ar": "سجل الاختبار غير موجود"},
    "thread_not_found": {"zh": "没有这个会话", "en": "Conversation not found", "ko": "대화를 찾을 수 없습니다",
                         "ja": "会話が見つかりません", "ru": "Диалог не найден", "ar": "المحادثة غير موجودة"},
    "empty_message": {"zh": "请先输入内容", "en": "Type something first", "ko": "먼저 내용을 입력하세요",
                      "ja": "先に内容を入力してください", "ru": "Сначала введите текст", "ar": "اكتب شيئًا أولًا"},
    "message_too_long": {"zh": "内容太长了，请精简到 8000 字以内", "en": "That's too long; keep it under 8000 characters", "ko": "너무 깁니다. 8000자 이내로 줄여 주세요",
                         "ja": "長すぎます。8000 文字以内にしてください", "ru": "Слишком длинно, сократите до 8000 символов", "ar": "النص طويل جدًا؛ اختصره إلى أقل من 8000 حرف"},
    "ai_failed": {"zh": "AI 服务调用失败：{e}", "en": "The AI service call failed: {e}", "ko": "AI 서비스 호출 실패: {e}",
                  "ja": "AI サービスの呼び出しに失敗しました：{e}", "ru": "Не удалось обратиться к сервису ИИ: {e}", "ar": "فشل الاتصال بخدمة الذكاء الاصطناعي: {e}"},
    "ai_bad_output": {"zh": "AI 的回复没法用：{e}", "en": "The AI's reply couldn't be used: {e}", "ko": "AI 응답을 사용할 수 없습니다: {e}",
                      "ja": "AI の返答を使えませんでした：{e}", "ru": "Ответ ИИ не удалось использовать: {e}", "ar": "تعذّر استخدام رد الذكاء الاصطناعي: {e}"},
    "ai_not_configured": {"zh": "还没有配置 DeepSeek API Key（项目根目录的 .env）", "en": "No DeepSeek API key configured (the .env file in the project folder)",
                          "ko": "DeepSeek API 키가 설정되지 않았습니다 (프로젝트 폴더의 .env)", "ja": "DeepSeek API キーが未設定です（プロジェクトフォルダの .env）",
                          "ru": "Ключ DeepSeek API не настроен (файл .env в папке проекта)", "ar": "لم يُعدّ مفتاح DeepSeek API (ملف .env في مجلد المشروع)"},
    "bad_kind": {"zh": "kind 只能是 full 或 rerun", "en": "kind must be full or rerun", "ko": "kind는 full 또는 rerun이어야 합니다",
                 "ja": "kind は full か rerun にしてください", "ru": "kind должен быть full или rerun", "ar": "يجب أن تكون kind إما full أو rerun"},
    "job_not_found": {"zh": "任务不存在（服务重启过？）", "en": "Task not found (did the service restart?)", "ko": "작업이 없습니다 (서비스가 재시작되었나요?)",
                      "ja": "タスクが見つかりません（サービスが再起動しましたか？）", "ru": "Задача не найдена (сервис перезапускался?)", "ar": "المهمة غير موجودة (هل أُعيد تشغيل الخدمة؟)"},
    "no_local_data": {"zh": "本地没有 {symbol} 的数据", "en": "No local data for {symbol}", "ko": "{symbol}의 로컬 데이터가 없습니다",
                      "ja": "{symbol} のローカルデータがありません", "ru": "Нет локальных данных по {symbol}", "ar": "لا توجد بيانات محلية لـ {symbol}"},
    "forbidden_host": {"zh": "只允许本机访问", "en": "Only local access is allowed", "ko": "로컬 접근만 허용됩니다",
                       "ja": "ローカルからのアクセスのみ許可されています", "ru": "Разрешён только локальный доступ", "ar": "يُسمح بالوصول المحلي فقط"},
    "lookahead_detected": {
        "zh": "策略用到了未来数据，已拦下这次回测：在 {bar} 这一根，只给到这根为止的数据时 {column} = {truncated}，给全量数据时 = {full}。常见原因：全样本均值/标准差/分位数、用之后的高低点。",
        "en": "The strategy uses future data, so this backtest was blocked: at {bar}, {column} = {truncated} with data up to that bar but {full} with the full data. Common causes: full-sample means/std/quantiles or later highs/lows.",
        "ko": "전략이 미래 데이터를 사용해 이번 백테스트를 막았습니다: {bar}에서 그 봉까지의 데이터로는 {column} = {truncated}, 전체 데이터로는 {full}. 흔한 원인: 전체 표본 평균/표준편차/분위수, 이후의 고가/저가 사용.",
        "ja": "戦略が未来のデータを使っているため、このバックテストを止めました：{bar} で、その足までのデータでは {column} = {truncated}、全データでは {full}。よくある原因：全期間の平均・標準偏差・分位数、後の高値安値の使用。",
        "ru": "Стратегия использует будущие данные, бэктест остановлен: на {bar} {column} = {truncated} по данным до этой свечи и {full} по всем данным. Частые причины: средние/СКО/квантили по всей выборке, будущие максимумы/минимумы.",
        "ar": "تستخدم الاستراتيجية بيانات مستقبلية، لذا أُوقف هذا الاختبار: عند {bar} كانت {column} = {truncated} بالبيانات حتى تلك الشمعة و{full} بالبيانات الكاملة. أسباب شائعة: متوسطات/انحرافات/مئينات العينة كلها أو قمم وقيعان لاحقة.",
    },
    "inquiry_not_found": {"zh": "没有这个问询会话", "en": "Inquiry not found", "ko": "문의 대화를 찾을 수 없습니다",
                          "ja": "問い合わせが見つかりません", "ru": "Запрос не найден", "ar": "الاستفسار غير موجود"},
    "material_unavailable": {"zh": "这份报告已不可用（来源移走或记录已删除）", "en": "This report is no longer available (its source moved or the record was deleted)",
                             "ko": "이 보고서를 더 이상 사용할 수 없습니다 (출처가 이동했거나 기록이 삭제됨)",
                             "ja": "このレポートは利用できなくなりました（ソースの移動または記録の削除）",
                             "ru": "Отчёт недоступен (источник перемещён или запись удалена)",
                             "ar": "هذا التقرير لم يعد متاحًا (نُقل المصدر أو حُذف السجل)"},
    "bad_ref": {"zh": "报告引用格式不对", "en": "Invalid report reference", "ko": "보고서 참조 형식이 올바르지 않습니다",
                "ja": "レポート参照の形式が正しくありません", "ru": "Неверная ссылка на отчёт", "ar": "مرجع التقرير غير صالح"},
    "draft_not_runnable": {"zh": "这张草稿缺少复现材料，不能直接运行", "en": "This draft lacks what's needed to reproduce it and can't run directly",
                           "ko": "이 초안은 재현 자료가 부족해 바로 실행할 수 없습니다", "ja": "この草案は再現に必要な材料が足りず、直接実行できません",
                           "ru": "В черновике не хватает данных для воспроизведения, запустить нельзя", "ar": "تفتقر هذه المسودة إلى مواد إعادة الإنتاج ولا يمكن تشغيلها مباشرة"},
    "missing_header": {"zh": "缺少请求头", "en": "Missing request header", "ko": "요청 헤더가 없습니다",
                       "ja": "リクエストヘッダーがありません", "ru": "Отсутствует заголовок запроса", "ar": "ترويسة الطلب مفقودة"},
}


def norm_lang(lang) -> str:
    lang = str(lang or "zh")[:2].lower()
    return lang if lang in LANGS else "zh"


def msg(key: str, lang="zh", **params) -> str:
    table = MESSAGES.get(key) or {}
    text = table.get(norm_lang(lang)) or table.get("en") or key
    return text.format(**params) if params else text
