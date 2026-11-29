# Оригинальная иллюстрация меню

## Обновление 29.11.2026

`kingdom-v2.png` и `world-creation-v2.png` созданы встроенным imagegen
по поручению владельца специально для DND-NCFU. Размер каждого — 1672 × 941.
Это новые оригинальные сцены; старые файлы не перезаписаны. Сторонних
иллюстраций, логотипов, надписей и персонажей других игр не использовано.
Фон создания мира цельный, вместо растягивания полосы 1254 × 418 из атласа.

SHA-256:

```text
kingdom-v2.png       1cbd2bc35037dd97c6334b793ec6ea393afb88d30b69f02b73fad8345e19e5bd
world-creation-v2.png 6edbb9be3fcf0f9009074fe492efea1ae44636452283a4bd87caafc18b21da6f
music/forest.wav    e93d17315253aad29c0fd8e5fbfa01f06cde9fb1a1806560250f02a1e19aa172
music/harbor.wav    b3c831c3ad758c0a9c774b45d30f59b3b80d156ae06ccfd2f4608abf6d4cc4d6
music/hearth.wav    c73995b3d60570f137870ee4db700616cea6bf03a749722e6172f1b432da530c
```

Музыка — оригинальная процедурная композиция скрипта
`scripts/create_fantasy_music.py`: три петли по 48 секунд, 22050 Гц,
стерео PCM 16 бит. Чужие мелодии, сэмплы и аудиозаписи не включались.
Это авторские материалы проекта, не материалы SRD. Работают с диска.

### Промпт kingdom-v2.png

Use case: stylized-concept. Create an original high resolution widescreen background illustration for a polished dark fantasy roleplaying desktop game menu. Landscape 16:9, largest available resolution. Painterly premium fantasy book cover aesthetic, fine architectural detail, atmospheric depth, natural muted midnight blue and slate teal with restrained warm amber lantern light. An ancient hilltop castle and stone bridge on the left, distant misty mountain ranges and a winding river valley on the right, tiny warm lights of a medieval harbor settlement. Twilight after sunset. The central lower half should be calm dark mist and forest, visually quiet to support an interface overlay. Beautiful and inviting rather than grim horror, convincing scale, carefully composed silhouettes. No text, no lettering, no interface, no logo, no watermark. Project asset filename intended kingdom-v2.png.

### Промпт world-creation-v2.png

Use case: stylized-concept. Original widescreen 16:9 background illustration for a fantasy game world creation screen, largest supported resolution, beautifully detailed painterly fantasy art. A cartographer's candlelit oak desk in an old stone study, a large unlabelled parchment map of an imaginary archipelago lies across the foreground, antique brass compass, a few rolled maps at the edge. Beyond a tall arched window, a misty medieval coastal town and distant mountains at blue twilight. Composition must have a dark quiet central area with sparse detail for overlaying interface text; the glowing brass compass and candle on far left, the distant window on far right, warm restrained gold and deep slate blue color scheme, delicate realistic paper and wood texture, atmospheric light, sophisticated and welcoming. Full bleed ONE continuous scene, NOT a collage, NOT multiple panels. No people, no readable writing, no lettering, no labels, no logo, no user interface, no watermark. Intended asset world-creation-v2.png.

## Исходные материалы

kingdom.png создана 2026-10-20 инструментом генерации изображений OpenAI по
заданию владельца DND-NCFU специально для проекта. Чужие иллюстрации и игровые
ассеты не использованы как исходник. Изображение не является материалом SRD.
Шрифты не поставляются: используются установленные в ОС Segoe UI/Georgia и
доступные Qt замены. Фон загружается только с диска.

SHA-256: b1c7a6d583c571b7e1476bef4d2a3692e017c31b577d080b0bba958795f13275

DND-NCFU.png и DND-NCFU.ico — оригинальная эмблема (щит, меч, кристаллы),
построенная scripts/create_app_icon.py средствами QPainter. Сторонние товарные
знаки, изображения и шрифтовые файлы не использованы. Иконка содержит размеры
16, 32, 48, 64, 128 и 256 пикселей. Заставка использует прежний kingdom.png:
параллакс и частицы рисует Qt; видеокодеки и загрузка изображений из сети не нужны.
