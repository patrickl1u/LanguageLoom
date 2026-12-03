"""Practice-specific Discord UI language packs."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping


@dataclass(frozen=True)
class PracticeExerciseOption:
    """Localized select-menu text for one practice exercise."""

    value: str
    label: str
    description: str


@dataclass(frozen=True)
class PracticeTextPack:
    """Localized text used by Discord practice presentation code."""

    locale: str
    strings: Mapping[str, str]
    exercise_options: tuple[PracticeExerciseOption, ...]
    drill_type_labels: Mapping[str, str]
    weak_reason_labels: Mapping[str, str]

    def s(self, key: str, **values: object) -> str:
        """Return a formatted localized string."""
        template = self.strings[key]
        return template.format(**values) if values else template

    def drill_type_label(self, value: str) -> str:
        """Return a localized drill-type label."""
        return self.drill_type_labels.get(value, value)

    def weak_reason_label(self, value: str) -> str:
        """Return a localized weak-card reason label."""
        return self.weak_reason_labels.get(value, value)

    def daily_plan_reason(self, *, due_count: int, missed_count: int, weak_count: int) -> str:
        """Return a localized daily-plan reason from plan counts."""
        if due_count:
            return self.s("daily_plan_reason_due")
        if missed_count:
            return self.s("daily_plan_reason_missed")
        if weak_count:
            return self.s("daily_plan_reason_weak")
        return self.s("daily_plan_reason_empty")

    def daily_plan_recommendations(
        self,
        *,
        due_count: int,
        missed_count: int,
        weak_count: int,
    ) -> tuple[str, ...]:
        """Return localized daily-plan recommendations from plan counts."""
        recommendations: list[str] = []
        if due_count:
            recommendations.append(self.s("daily_plan_recommend_due", due_count=due_count))
        if missed_count:
            recommendations.append(self.s("daily_plan_recommend_missed"))
            recommendations.append(self.s("daily_plan_recommend_writing"))
        if weak_count:
            recommendations.append(self.s("daily_plan_recommend_weak"))
        if missed_count or weak_count:
            recommendations.append(self.s("daily_plan_recommend_audio"))
        if not recommendations:
            recommendations.append(self.s("daily_plan_recommend_empty"))
        return tuple(recommendations)


CHINESE_PRACTICE_TEXT = PracticeTextPack(
    locale="zh",
    strings=MappingProxyType(
        {
            "access_channel_title": "频道不匹配",
            "access_channel_message": "请在配置好的练习频道使用 `/practice`。",
            "access_user_title": "没有练习权限",
            "access_user_message": "练习功能目前只开放给配置好的用户。",
            "anki_connect_error_message": "请确认 Anki Desktop 正在运行。`{error}`",
            "anki_connect_error_title": "无法连接 AnkiConnect",
            "audio_dictation_prompt": "请听附件音频，然后直接在频道输入你听到的中文句子。",
            "audio_dictation_result_message": "已记录本次听写结果。",
            "audio_dictation_result_review": "听写需要复习",
            "audio_dictation_result_success": "听写正确",
            "audio_dictation_title": "听写练习",
            "audio_generation_failed_message": "没有生成音频文件。",
            "audio_generation_failed_title": "音频生成失败",
            "audio_passage_empty_reason": "没有找到带例句的错题或薄弱卡片。",
            "audio_passage_empty_suggestion": "可以先做 Anki 复习制造进度信号，或给卡片补充例句。",
            "audio_passage_empty_title": "没有可用听力材料",
            "audio_passage_error_title": "暂时无法创建听力理解",
            "audio_passage_grade_error_title": "暂时无法批改听力理解",
            "audio_passage_grade_title": "听力理解结果",
            "audio_passage_prompt": "请听附件里的短文，然后直接在频道用中文回答问题。",
            "audio_passage_text_field": "原文",
            "audio_passage_title": "听力理解练习",
            "button_cancel": "取消",
            "button_finish": "结束",
            "button_manual_input": "手动输入",
            "button_repeat": "再来一次",
            "button_skip": "跳过",
            "button_stats": "查看统计",
            "button_submitted": "已提交",
            "card_definition_label": "释义",
            "card_example_label": "例句",
            "card_missing_pinyin": "缺失",
            "card_pinyin_label": "拼音",
            "card_pos_label": "词性",
            "card_showing_first_ten": "只显示前 10 张卡片。",
            "card_variants_label": "可接受写法",
            "cancelled_message": "本次练习没有记录成绩。",
            "cancelled_title": "已取消",
            "daily_plan_empty": "今天没有推荐练习。",
            "daily_plan_reason_due": "有到期卡片可纳入今天的练习。",
            "daily_plan_reason_empty": "没有发现到期、错题或薄弱卡片。",
            "daily_plan_reason_missed": "近期错题最值得优先修复。",
            "daily_plan_reason_weak": "目前没有到期复习，但还有薄弱卡片可以巩固。",
            "daily_plan_recommend_audio": "最后做听力短文理解，巩固语境和听辨。",
            "daily_plan_recommend_due": "把 Anki 到期卡片纳入练习：{due_count} 张。",
            "daily_plan_recommend_empty": "今天没有紧急卡片；可以做一组轻量阅读，或直接收工。",
            "daily_plan_recommend_missed": "做近期错题填空，优先修复今天答错的卡片。",
            "daily_plan_recommend_weak": "做薄弱卡片填空，检查回忆是否稳定。",
            "daily_plan_recommend_writing": "做造句练习，把薄弱词转成主动输出。",
            "daily_plan_recommendations_field": "建议顺序",
            "daily_plan_summary_field": "摘要",
            "daily_plan_summary_value": "待复习：`{due_count}`  |  今日错题：`{missed_count}`  |  薄弱词：`{weak_count}`",
            "daily_plan_title": "今日学习计划",
            "dictation_empty_reason": "没有找到带可用例句的薄弱卡片。",
            "dictation_empty_suggestion": "可以先做薄弱填空或补充例句，再回来做听写。",
            "dictation_empty_title": "没有听写材料",
            "drill_summary_missed": "需要复习",
            "drill_summary_rate": "正确率",
            "drill_summary_text": "练习完成：{correct_count}/{total} 题正确",
            "drill_summary_title": "练习完成",
            "due_cards_title": "到期卡片",
            "empty_due_reason": "没有找到带可用例句的到期卡片。",
            "empty_due_suggestion": "先完成 Anki 同步，或给到期卡片补充例句后再试。",
            "empty_due_title": "没有可练习卡片",
            "empty_field_try": "可以试试",
            "empty_missed_reason": "最近 {days} 天没有找到带可用例句的错题。",
            "empty_missed_suggestion": "可以扩大 `days`，或改做薄弱卡片填空、阅读理解。",
            "empty_missed_title": "没有近期错题",
            "empty_weak_drill_reason": "没有找到足够带可用例句的薄弱卡片。",
            "empty_weak_drill_suggestion": "可以降低 `count`，先做 Anki 复习，或补充卡片例句。",
            "empty_weak_reason": "没有找到带可用例句的薄弱卡片。",
            "empty_weak_suggestion": "可以先做 Anki 复习，或给薄弱卡片补充例句后再练。",
            "empty_weak_title": "没有薄弱卡片",
            "generic_no_cards": "没有找到可用卡片。",
            "llm_missing_message": "请设置 `EXERCISES_LLM_PROVIDER=ollama` 或 `llama_cpp`。",
            "llm_missing_title": "练习 LLM 尚未配置",
            "next_audio_message": "用短文听力巩固语境。",
            "next_audio_title": "下一项：听力理解",
            "next_cannot_repeat": "这个练习不能直接重复。",
            "next_already_requested": "请求已收到，请按照下面的提示继续。",
            "next_preparing": "正在准备…请按照下面出现的提示继续。",
            "next_failed": "无法完成请求，请重试。",
            "next_finished": "本次请求已结束。请使用最新的练习提示。",
            "next_done_message": "下面是你的练习统计。",
            "next_done_title": "今天的练习完成",
            "next_missed_message": "先修复最近答错的卡片。",
            "next_missed_title": "下一项：近期错题填空",
            "next_reading_message": "用错题或薄弱词放进语境里练。",
            "next_reading_title": "下一项：阅读理解",
            "next_review_anki_message": "练习会把到期卡片纳入材料，但不会更新 Anki 复习进度。",
            "next_review_anki_title": "有到期卡片可练",
            "next_weak_message": "主练习已完成，再用填空检查回忆。",
            "next_weak_title": "最后一项：薄弱填空",
            "next_writing_message": "把薄弱词转成主动输出。",
            "next_writing_title": "下一项：造句练习",
            "owner_locked": "这不是你的练习。",
            "practice_help": (
                "**练习中心**\n"
                "使用 `/practice` 打开练习菜单，或直接选择练习：\n\n"
                "`/practice exercise:recommended` - 开始学习\n"
                "`/practice exercise:quiz_weak` - 薄弱卡片填空\n"
                "`/practice exercise:quiz_missed` - 近期错题填空\n"
                "`/practice exercise:reading` - 阅读理解\n"
                "`/practice exercise:writing` - 造句练习\n"
                "`/practice exercise:audio_dictation` - 听写一句话\n"
                "`/practice exercise:audio_passage` - 听力理解\n"
                "`/practice exercise:stats` - 查看近期练习统计"
            ),
            "practice_menu_description": "从下拉菜单选择练习，或直接使用 `/practice exercise:<name>`。",
            "practice_menu_options_name": "选项",
            "practice_menu_options_value": "`count` 控制多卡片练习数量，`days` 控制错题回看天数。",
            "practice_menu_output_name": "输出",
            "practice_menu_output_value": "造句练习，并由练习 LLM 给出反馈",
            "practice_menu_recall_name": "回忆",
            "practice_menu_recall_value": "薄弱填空、错题填空、到期卡片填空、听写",
            "practice_menu_reading_name": "理解",
            "practice_menu_reading_value": "阅读理解、听力短文理解",
            "practice_menu_title": "练习中心",
            "practice_plan_error_title": "暂时无法生成计划",
            "practice_start_error_title": "暂时无法开始练习",
            "quiz_answer_field": "作答",
            "quiz_answer_instruction": "请选择按钮；如果没有合适按钮，可以点「手动输入」，然后直接在频道输入答案。",
            "quiz_correct_message": "这张卡片已记录为正确。",
            "quiz_correct_title": "答对了",
            "quiz_expected_answer_field": "正确答案",
            "quiz_incorrect_message": "这张卡片已记录为需要复习。",
            "quiz_incorrect_title": "还不对",
            "quiz_original_sentence_field": "原句",
            "quiz_prefix_default": "填空题",
            "quiz_sequence_prefix": "第 {index}/{total} 题",
            "quiz_text_answer_instruction": "直接在频道输入缺失的词。",
            "quiz_word_bank_empty": "没有选项；请手动输入缺失的词。",
            "quiz_word_bank_field": "词库",
            "reading_answer_instruction": "直接在频道输入中文编号答案，一次发完。",
            "reading_empty_reason": "没有找到带例句的错题或薄弱卡片。",
            "reading_empty_suggestion": "可以先做 Anki 复习，或给卡片补充例句后再试。",
            "reading_empty_title": "没有可用阅读材料",
            "reading_error_title": "暂时无法创建阅读练习",
            "reading_grade_error_title": "暂时无法批改阅读练习",
            "reading_no_questions": "没有问题。",
            "reading_no_words": "未列出",
            "reading_prompt_question_field": "问题",
            "reading_prompt_word_field": "词语",
            "reading_result_correct": "正确",
            "reading_result_feedback_empty": "没有反馈。",
            "reading_result_score": "分数：`{score:.0%}`",
            "reading_result_title": "阅读结果",
            "reading_result_wrong": "需要改进",
            "reading_title": "阅读练习",
            "select_placeholder": "选择练习...",
            "skipped_message": "这题没有记录成绩。",
            "skipped_title": "已跳过",
            "stats_average": "平均",
            "stats_correct": "正确",
            "stats_drill_items": "练习项目",
            "stats_drill_streak": "连续练习",
            "stats_drill_types": "练习类型",
            "stats_error_title": "暂时无法读取统计",
            "stats_latest_feedback": "最近反馈",
            "stats_most_missed": "常错词",
            "stats_no_writing": "还没有造句记录。",
            "stats_score_average": "平均分",
            "stats_score_recent": "近期趋势",
            "stats_timezone": "时区",
            "stats_title": "练习统计",
            "stats_today": "今天",
            "stats_week": "最近 7 天",
            "stats_writing_attempts": "次数",
            "stats_writing_common_feedback": "常见反馈",
            "stats_writing_missing": "常漏词",
            "stats_writing_title": "造句进度",
            "sync_required_title": "需要同步",
            "timeout_message": "本次练习已取消，没有记录成绩。",
            "timeout_message_short": "本次练习已取消。",
            "timeout_title": "时间到了",
            "weak_card_evidence_missing": "证据不足",
            "weak_card_reason": "原因",
            "weak_card_score": "分数",
            "weak_cards_title": "薄弱卡片",
            "writing_answer_instruction": "直接在频道输入中文造句，一次发完。",
            "writing_empty_reason": "没有找到可用于造句的错题或薄弱卡片。",
            "writing_empty_suggestion": "可以先做 Anki 复习，或用 `/practice exercise:quiz_weak` 检查薄弱卡片。",
            "writing_empty_title": "没有可用造句材料",
            "writing_error_title": "暂时无法创建造句练习",
            "writing_grade_error_title": "暂时无法批改造句练习",
            "writing_missing_sentence": "缺少句子",
            "writing_prompt_intro": "请为每个词各写一个自然的普通话句子，每行一个句子。",
            "writing_prompt_words_field": "词语",
            "writing_result_title": "造句结果",
            "writing_title": "造句练习",
        }
    ),
    exercise_options=(
        PracticeExerciseOption("recommended", "学习", "开始下一项练习"),
        PracticeExerciseOption("plan", "今日计划", "查看推荐练习顺序"),
        PracticeExerciseOption("stats", "练习统计", "查看近期表现"),
        PracticeExerciseOption("quiz_due", "到期卡片填空", "练习 Anki 到期卡片"),
        PracticeExerciseOption("quiz_missed", "近期错题填空", "修复最近答错的卡片"),
        PracticeExerciseOption("quiz_weak", "薄弱卡片填空", "检查薄弱卡片回忆"),
        PracticeExerciseOption("reading", "阅读理解", "根据卡片例句回答问题"),
        PracticeExerciseOption("writing", "造句练习", "用目标词造句并获得反馈"),
        PracticeExerciseOption("audio_dictation", "听写一句话", "听音频输入完整句子"),
        PracticeExerciseOption("audio_passage", "听力短文理解", "听短文并回答问题"),
    ),
    drill_type_labels=MappingProxyType(
        {
            "audio_passage": "听力理解",
            "audio_weak": "听写",
            "due": "到期填空",
            "missed": "错题填空",
            "reading": "阅读理解",
            "weak": "薄弱填空",
            "weak_drill": "薄弱填空组",
            "writing": "造句练习",
        }
    ),
    weak_reason_labels=MappingProxyType(
        {
            "今天答错": "今天答错",
            "近期答错": "近期答错",
            "已经到期": "已经到期",
            "多次复习后间隔仍短": "多次复习后间隔仍短",
            "leech 标记": "leech 标记",
        }
    ),
)


ENGLISH_PRACTICE_TEXT = PracticeTextPack(
    locale="en",
    strings=MappingProxyType(
        {
            "access_channel_title": "Wrong Channel",
            "access_channel_message": "Use `/practice` in the configured practice channel.",
            "access_user_title": "No Practice Access",
            "access_user_message": "Practice is currently limited to configured users.",
            "anki_connect_error_message": "Confirm Anki Desktop is running. `{error}`",
            "anki_connect_error_title": "Could Not Connect to AnkiConnect",
            "audio_dictation_prompt": "Listen to the attached audio, then type the full Chinese sentence in this channel.",
            "audio_dictation_result_message": "This dictation attempt has been recorded.",
            "audio_dictation_result_review": "Dictation Needs Review",
            "audio_dictation_result_success": "Dictation Correct",
            "audio_dictation_title": "Dictation",
            "audio_generation_failed_message": "No audio file was generated.",
            "audio_generation_failed_title": "Audio Generation Failed",
            "audio_passage_empty_reason": "No missed or weak cards with example sentences were found.",
            "audio_passage_empty_suggestion": "Review in Anki to create progress signals, or add example sentences to cards.",
            "audio_passage_empty_title": "No Listening Material",
            "audio_passage_error_title": "Could Not Create Listening Drill",
            "audio_passage_grade_error_title": "Could Not Grade Listening Drill",
            "audio_passage_grade_title": "Listening Result",
            "audio_passage_prompt": "Listen to the attached passage, then type your answers in Chinese in this channel.",
            "audio_passage_text_field": "Transcript",
            "audio_passage_title": "Listening Comprehension",
            "button_cancel": "Cancel",
            "button_finish": "Finish",
            "button_manual_input": "Manual Input",
            "button_repeat": "Repeat",
            "button_skip": "Skip",
            "button_stats": "View Stats",
            "button_submitted": "Submitted",
            "card_definition_label": "Definition",
            "card_example_label": "Example",
            "card_missing_pinyin": "Missing",
            "card_pinyin_label": "Pinyin",
            "card_pos_label": "POS",
            "card_showing_first_ten": "Showing the first 10 cards only.",
            "card_variants_label": "Accepted Forms",
            "cancelled_message": "This practice item was not recorded.",
            "cancelled_title": "Cancelled",
            "daily_plan_empty": "No practice recommendation today.",
            "daily_plan_reason_due": "Due cards are available as study material today.",
            "daily_plan_reason_empty": "No due, missed, or weak cards were found.",
            "daily_plan_reason_missed": "Recent misses are the highest-priority cards to repair.",
            "daily_plan_reason_weak": "There are no due reviews, but weak cards can still be reinforced.",
            "daily_plan_recommend_audio": "Finish with listening comprehension to reinforce context and recognition.",
            "daily_plan_recommend_due": "Use Anki due cards as practice material: {due_count} cards.",
            "daily_plan_recommend_empty": "No urgent cards today; do a light reading drill or stop here.",
            "daily_plan_recommend_missed": "Do recent-miss cloze practice to repair cards missed today.",
            "daily_plan_recommend_weak": "Do weak-card cloze practice to check recall stability.",
            "daily_plan_recommend_writing": "Do sentence writing to turn weak words into active production.",
            "daily_plan_recommendations_field": "Recommended Order",
            "daily_plan_summary_field": "Summary",
            "daily_plan_summary_value": "Due: `{due_count}`  |  Missed today: `{missed_count}`  |  Weak: `{weak_count}`",
            "daily_plan_title": "Today's Practice Plan",
            "dictation_empty_reason": "No weak cards with usable example sentences were found.",
            "dictation_empty_suggestion": "Try weak-card cloze practice first, or add examples before dictation.",
            "dictation_empty_title": "No Dictation Material",
            "drill_summary_missed": "Needs Review",
            "drill_summary_rate": "Accuracy",
            "drill_summary_text": "Practice complete: {correct_count}/{total} correct",
            "drill_summary_title": "Practice Complete",
            "due_cards_title": "Due Cards",
            "empty_due_reason": "No due cards with usable example sentences were found.",
            "empty_due_suggestion": "Sync Anki first, or add examples to due cards and try again.",
            "empty_due_title": "No Practice Cards",
            "empty_field_try": "Try This",
            "empty_missed_reason": "No missed cards with usable example sentences were found in the last {days} days.",
            "empty_missed_suggestion": "Increase `days`, or try weak-card cloze or reading practice.",
            "empty_missed_title": "No Recent Misses",
            "empty_weak_drill_reason": "Not enough weak cards with usable example sentences were found.",
            "empty_weak_drill_suggestion": "Lower `count`, review in Anki first, or add card examples.",
            "empty_weak_reason": "No weak cards with usable example sentences were found.",
            "empty_weak_suggestion": "Review in Anki first, or add examples to weak cards before practicing.",
            "empty_weak_title": "No Weak Cards",
            "generic_no_cards": "No usable cards were found.",
            "llm_missing_message": "Set `EXERCISES_LLM_PROVIDER=ollama` or `llama_cpp`.",
            "llm_missing_title": "Practice LLM Not Configured",
            "next_audio_message": "Reinforce context with a short listening passage.",
            "next_audio_title": "Next: Listening Comprehension",
            "next_cannot_repeat": "This exercise cannot be repeated directly.",
            "next_already_requested": "This request was already accepted. Continue with the prompts below.",
            "next_preparing": "Preparing… Continue with the prompts that appear below.",
            "next_failed": "This request could not be completed. Please try again.",
            "next_finished": "This request has finished. Use the newest practice controls.",
            "next_done_message": "Here are your practice stats.",
            "next_done_title": "Today's Practice Is Complete",
            "next_missed_message": "Repair recently missed cards first.",
            "next_missed_title": "Next: Recent-Miss Cloze",
            "next_reading_message": "Put missed or weak words back into context.",
            "next_reading_title": "Next: Reading Comprehension",
            "next_review_anki_message": "Practice can use due cards, but it does not update Anki scheduling.",
            "next_review_anki_title": "Due Cards Available",
            "next_weak_message": "Main practice is done; use cloze to check recall.",
            "next_weak_title": "Final: Weak-Card Cloze",
            "next_writing_message": "Turn weak words into active production.",
            "next_writing_title": "Next: Sentence Writing",
            "owner_locked": "This is not your practice session.",
            "practice_help": (
                "**Practice Center**\n"
                "Use `/practice` to open the practice menu, or choose an exercise directly:\n\n"
                "`/practice exercise:recommended` - start studying\n"
                "`/practice exercise:quiz_weak` - weak-card cloze\n"
                "`/practice exercise:quiz_missed` - recent-miss cloze\n"
                "`/practice exercise:reading` - reading comprehension\n"
                "`/practice exercise:writing` - sentence writing\n"
                "`/practice exercise:audio_dictation` - one-sentence dictation\n"
                "`/practice exercise:audio_passage` - listening comprehension\n"
                "`/practice exercise:stats` - recent practice stats"
            ),
            "practice_menu_description": "Choose an exercise from the menu, or use `/practice exercise:<name>` directly.",
            "practice_menu_options_name": "Options",
            "practice_menu_options_value": "`count` controls multi-card drills; `days` controls the recent-miss lookback.",
            "practice_menu_output_name": "Output",
            "practice_menu_output_value": "Sentence writing with feedback from the practice LLM",
            "practice_menu_recall_name": "Recall",
            "practice_menu_recall_value": "Weak-card cloze, recent-miss cloze, due-card cloze, dictation",
            "practice_menu_reading_name": "Comprehension",
            "practice_menu_reading_value": "Reading comprehension and listening passage comprehension",
            "practice_menu_title": "Practice Center",
            "practice_plan_error_title": "Could Not Create Plan",
            "practice_start_error_title": "Could Not Start Practice",
            "quiz_answer_field": "Answer",
            "quiz_answer_instruction": "Choose a button; if none fit, click Manual Input and then type your answer in this channel.",
            "quiz_correct_message": "This card was recorded as correct.",
            "quiz_correct_title": "Correct",
            "quiz_expected_answer_field": "Expected Answer",
            "quiz_incorrect_message": "This card was recorded as needing review.",
            "quiz_incorrect_title": "Not Quite",
            "quiz_original_sentence_field": "Original Sentence",
            "quiz_prefix_default": "Cloze",
            "quiz_sequence_prefix": "Question {index}/{total}",
            "quiz_text_answer_instruction": "Type the missing word in this channel.",
            "quiz_word_bank_empty": "No choices are available; enter the missing word manually.",
            "quiz_word_bank_field": "Word Bank",
            "reading_answer_instruction": "Type numbered Chinese answers in this channel, all in one response.",
            "reading_empty_reason": "No missed or weak cards with example sentences were found.",
            "reading_empty_suggestion": "Review in Anki first, or add examples to cards and try again.",
            "reading_empty_title": "No Reading Material",
            "reading_error_title": "Could Not Create Reading Drill",
            "reading_grade_error_title": "Could Not Grade Reading Drill",
            "reading_no_questions": "No questions.",
            "reading_no_words": "Not listed",
            "reading_prompt_question_field": "Questions",
            "reading_prompt_word_field": "Words",
            "reading_result_correct": "Correct",
            "reading_result_feedback_empty": "No feedback.",
            "reading_result_score": "Score: `{score:.0%}`",
            "reading_result_title": "Reading Result",
            "reading_result_wrong": "Needs Work",
            "reading_title": "Reading Comprehension",
            "select_placeholder": "Choose an exercise...",
            "skipped_message": "This question was not recorded.",
            "skipped_title": "Skipped",
            "stats_average": "average",
            "stats_correct": "correct",
            "stats_drill_items": "Drill Items",
            "stats_drill_streak": "Practice Streak",
            "stats_drill_types": "Exercise Types",
            "stats_error_title": "Could Not Read Stats",
            "stats_latest_feedback": "Latest Feedback",
            "stats_most_missed": "Most Missed",
            "stats_no_writing": "No sentence-writing records yet.",
            "stats_score_average": "Average Score",
            "stats_score_recent": "Recent Trend",
            "stats_timezone": "Timezone",
            "stats_title": "Practice Stats",
            "stats_today": "Today",
            "stats_week": "Last 7 Days",
            "stats_writing_attempts": "Attempts",
            "stats_writing_common_feedback": "Common Feedback",
            "stats_writing_missing": "Often Missing",
            "stats_writing_title": "Writing Progress",
            "sync_required_title": "Sync Required",
            "timeout_message": "This practice item timed out and was not recorded.",
            "timeout_message_short": "This practice item timed out.",
            "timeout_title": "Timed Out",
            "weak_card_evidence_missing": "Not enough evidence",
            "weak_card_reason": "Reason",
            "weak_card_score": "Score",
            "weak_cards_title": "Weak Cards",
            "writing_answer_instruction": "Type one Chinese sentence per word in this channel.",
            "writing_empty_reason": "No missed or weak cards were available for sentence writing.",
            "writing_empty_suggestion": "Review in Anki first, or use `/practice exercise:quiz_weak` to check weak cards.",
            "writing_empty_title": "No Writing Material",
            "writing_error_title": "Could Not Create Writing Drill",
            "writing_grade_error_title": "Could Not Grade Writing Drill",
            "writing_missing_sentence": "Missing Sentence",
            "writing_prompt_intro": "Write one natural Mandarin sentence for each word, one sentence per line.",
            "writing_prompt_words_field": "Words",
            "writing_result_title": "Writing Result",
            "writing_title": "Sentence Writing",
        }
    ),
    exercise_options=(
        PracticeExerciseOption("recommended", "Study", "Start the next practice item"),
        PracticeExerciseOption("plan", "Today's Plan", "Show the recommended practice order"),
        PracticeExerciseOption("stats", "Practice Stats", "Show recent performance"),
        PracticeExerciseOption("quiz_due", "Due-Card Cloze", "Practice Anki due cards"),
        PracticeExerciseOption("quiz_missed", "Recent-Miss Cloze", "Repair recently missed cards"),
        PracticeExerciseOption("quiz_weak", "Weak-Card Cloze", "Check recall for weak cards"),
        PracticeExerciseOption("reading", "Reading Comprehension", "Answer questions from card examples"),
        PracticeExerciseOption("writing", "Sentence Writing", "Use target words in sentences and get feedback"),
        PracticeExerciseOption("audio_dictation", "Sentence Dictation", "Listen and enter the full sentence"),
        PracticeExerciseOption("audio_passage", "Listening Comprehension", "Listen to a passage and answer questions"),
    ),
    drill_type_labels=MappingProxyType(
        {
            "audio_passage": "Listening",
            "audio_weak": "Dictation",
            "due": "Due Cloze",
            "missed": "Missed Cloze",
            "reading": "Reading",
            "weak": "Weak Cloze",
            "weak_drill": "Weak Cloze Set",
            "writing": "Writing",
        }
    ),
    weak_reason_labels=MappingProxyType(
        {
            "今天答错": "missed today",
            "近期答错": "missed recently",
            "已经到期": "due",
            "多次复习后间隔仍短": "short interval after repeated reviews",
            "leech 标记": "leech tag",
        }
    ),
)


def practice_text_pack_for_locale(locale: str) -> PracticeTextPack:
    """Return the practice text pack for a normalized locale."""
    return ENGLISH_PRACTICE_TEXT if locale == "en" else CHINESE_PRACTICE_TEXT
