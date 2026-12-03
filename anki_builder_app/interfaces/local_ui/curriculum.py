"""Aligned rehearsal lessons; depths describe topics, not certified proficiency."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Module:
    id: str
    depth: int
    title: str
    subtitle: str
    stage: str
    sample: str


MODULES = (
    Module("greetings", 0, "First words", "Greetings & courtesy", "Begin", "greetings"),
    Module("introductions", 1, "Meet someone", "Names, introductions & wellbeing", "Begin", "introductions"),
    Module("numbers-time", 2, "Make a plan", "Numbers, days & time", "Connect", "numbers-time"),
    Module("everyday", 3, "Everyday life", "Food, objects & simple actions", "Connect", "everyday"),
    Module("travel", 4, "Find your way", "Travel & getting around", "Explore", "travel"),
    Module("past-plans", 5, "Then & next", "Past experiences & future plans", "Explore", "past-plans"),
    Module("opinions", 6, "Make your point", "Preferences, reasons & opinions", "Express", "opinions"),
    Module("storytelling", 7, "Tell a story", "Sequences, contrast & reflection", "Express", "storytelling"),
)

# Values align with es/en/zh/ja/fr in the language catalog. Rehearsal content only.
LESSON_ENTRIES = {
    "greetings": [
        ("hello", "Hello (greeting)", [("hola", ""), ("hello", ""), ("你好", "nǐ hǎo"), ("こんにちは", ""), ("bonjour", "")]),
        ("thanks", "Thank you (gratitude)", [("gracias", ""), ("thank you", ""), ("谢谢", "xièxie"), ("ありがとう", ""), ("merci", "")]),
        ("goodbye", "Goodbye (farewell)", [("adiós", ""), ("goodbye", ""), ("再见", "zàijiàn"), ("さようなら", ""), ("au revoir", "")]),
        ("please", "Please (polite request)", [("por favor", ""), ("please", ""), ("请", "qǐng"), ("お願いします", "おねがいします"), ("s'il vous plaît", "")]),
    ],
    "introductions": [
        ("name", "My name is Ana.", [("Me llamo Ana.", ""), ("My name is Ana.", ""), ("我叫安娜。", "wǒ jiào Ānnà"), ("アナといいます。", ""), ("Je m'appelle Ana.", "")]),
        ("wellbeing", "How are you?", [("¿Cómo estás?", ""), ("How are you?", ""), ("你好吗？", "nǐ hǎo ma"), ("お元気ですか。", "おげんきですか"), ("Comment allez-vous ?", "")]),
        ("meeting", "Nice to meet you.", [("Mucho gusto.", ""), ("Nice to meet you.", ""), ("很高兴认识你。", "hěn gāoxìng rènshi nǐ"), ("はじめまして。", ""), ("Ravi de vous rencontrer.", "")]),
    ],
    "numbers-time": [
        ("one", "One (number)", [("uno", ""), ("one", ""), ("一", "yī"), ("一", "いち"), ("un", "")]),
        ("two", "Two (number)", [("dos", ""), ("two", ""), ("二", "èr"), ("二", "に"), ("deux", "")]),
        ("today", "Today", [("hoy", ""), ("today", ""), ("今天", "jīntiān"), ("今日", "きょう"), ("aujourd'hui", "")]),
        ("tomorrow", "Tomorrow", [("mañana", ""), ("tomorrow", ""), ("明天", "míngtiān"), ("明日", "あした"), ("demain", "")]),
    ],
    "past-plans": [
        ("yesterday", "Yesterday I went to the station.", [("Ayer fui a la estación.", ""), ("Yesterday I went to the station.", ""), ("昨天我去了火车站。", "zuótiān wǒ qù le huǒchēzhàn"), ("昨日、駅に行きました。", "きのう、えきにいきました"), ("Hier, je suis allé à la gare.", "")]),
        ("next-week", "Next week I will travel.", [("La semana que viene voy a viajar.", ""), ("Next week I will travel.", ""), ("下周我要去旅行。", "xià zhōu wǒ yào qù lǚxíng"), ("来週、旅行に行きます。", "らいしゅう、りょこうにいきます"), ("La semaine prochaine, je vais voyager.", "")]),
        ("experience", "I have been here before.", [("Ya he estado aquí.", ""), ("I have been here before.", ""), ("我以前来过这里。", "wǒ yǐqián lái guo zhèlǐ"), ("ここに来たことがあります。", "ここにきたことがあります"), ("Je suis déjà venu ici.", "")]),
    ],
    "opinions": [
        ("prefer", "I prefer to travel by train.", [("Prefiero viajar en tren.", ""), ("I prefer to travel by train.", ""), ("我更喜欢坐火车旅行。", "wǒ gèng xǐhuan zuò huǒchē lǚxíng"), ("電車で旅行するほうが好きです。", "でんしゃでりょこうするほうがすきです"), ("Je préfère voyager en train.", "")]),
        ("because", "I like this book because it is interesting.", [("Me gusta este libro porque es interesante.", ""), ("I like this book because it is interesting.", ""), ("我喜欢这本书，因为它很有趣。", "wǒ xǐhuan zhè běn shū, yīnwèi tā hěn yǒuqù"), ("この本は面白いので好きです。", "このほんはおもしろいのですきです"), ("J'aime ce livre parce qu'il est intéressant.", "")]),
        ("disagree", "I understand, but I disagree.", [("Entiendo, pero no estoy de acuerdo.", ""), ("I understand, but I disagree.", ""), ("我理解，但我不同意。", "wǒ lǐjiě, dàn wǒ bù tóngyì"), ("分かりますが、賛成できません。", "わかりますが、さんせいできません"), ("Je comprends, mais je ne suis pas d'accord.", "")]),
    ],
    "storytelling": [
        ("sequence", "First we arrived, then we looked for a hotel.", [("Primero llegamos y luego buscamos un hotel.", ""), ("First we arrived, then we looked for a hotel.", ""), ("我们先到了，然后找了一家酒店。", "wǒmen xiān dào le, ránhòu zhǎo le yì jiā jiǔdiàn"), ("まず到着して、それからホテルを探しました。", "まずとうちゃくして、それからホテルをさがしました"), ("D'abord, nous sommes arrivés, puis nous avons cherché un hôtel.", "")]),
        ("contrast", "Although it was raining, we went out.", [("Aunque llovía, salimos.", ""), ("Although it was raining, we went out.", ""), ("虽然下着雨，我们还是出去了。", "suīrán xià zhe yǔ, wǒmen háishi chūqù le"), ("雨が降っていましたが、出かけました。", "あめがふっていましたが、でかけました"), ("Bien qu'il pleuve, nous sommes sortis.", "")]),
        ("reflection", "If I had more time, I would stay longer.", [("Si tuviera más tiempo, me quedaría más.", ""), ("If I had more time, I would stay longer.", ""), ("如果我有更多时间，我会多待一会儿。", "rúguǒ wǒ yǒu gèng duō shíjiān, wǒ huì duō dāi yíhuìr"), ("もっと時間があれば、もう少し滞在したいです。", "もっとじかんがあれば、もうすこしたいざいしたいです"), ("Si j'avais plus de temps, je resterais plus longtemps.", "")]),
    ],
}
