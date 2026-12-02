"""把同一件商品拆成摆放和动作都不同的白底主图提示词。"""

MAX_SLOTS = 8

PRODUCT_RULES = (
    'Professional Amazon product photograph, square 1:1. '
    'The attached reference image is the exact product. '
    'Copy its silhouette, dye colors, pattern, material, parts, and count from that image. '
    'Do not redraw the product from memory and do not redesign it. '
    'Do not smooth an irregular outline into a circle, oval, rectangle, or blob. '
    'A crescent stays a crescent, with the same horns and the same inner curve. '
    'The reference image is for product identity only. '
    'Do not copy or nearly copy its pose, crop, angle, or arrangement. '
    'Rebuild a clearly different composition. '
    'Pure white background RGB 255,255,255. Remove any original background. '
    'No text, no letters, no watermark, no logo overlay, no badge, no border. '
    'Photorealistic studio catalog photo, soft even lighting, neutral white balance, sharp focus. '
    'The subject fills about 85% of the frame without resizing the product.'
)

# 每张图换一个明显不同的摆放。商品轮廓不变形，但构图不能照抄参考图。
STAGING = [
    ('rotated 90 degrees from the reference, long side vertical', 'straight-on front view, eye level'),
    ('turned onto the opposite axis from the reference', 'overhead view, clearly not the reference crop'),
    ('shifted into the left half and angled about 40 degrees', 'three-quarter view from the front left'),
    ('shifted into the right half, facing the opposite direction', 'high three-quarter view from the front right'),
    ('resting on another face, silhouette unchanged', 'exact side view'),
    ('moved into the upper half and rotated about 30 degrees', 'low front view, about 15 degrees'),
    ('placed on the opposite diagonal from the reference', 'rear three-quarter view'),
    ('moved to the lower left and turned around from the reference', 'slightly elevated front view'),
]

# 原图里的人要留下来，但姿势和方向必须换掉，避免和原图摆成一样。
USAGE_STAGING = [
    ('head toward the left, body extended, product placed differently from the reference', 'three-quarter view from the front left'),
    ('head toward the right, lying on the opposite side from the reference', 'overhead view'),
    ('body running from lower left to upper right, still the same activity', 'low side view'),
    ('body running from upper left to lower right, facing the other way', 'high three-quarter view'),
    ('seen from the side, head toward the camera left, product shifted', 'exact side view'),
    ('seen from above, body horizontal and reversed from the reference', 'overhead view from the opposite end'),
    ('person and product moved into the lower half, pose not copied', 'low front view'),
    ('person and product moved into the upper half, turned around', 'slightly elevated front view'),
]


def _join(value):
    if isinstance(value, list):
        return ', '.join(str(item).strip() for item in value if str(item).strip())
    return str(value or '').strip()


def _lines(value):
    if isinstance(value, str):
        value = [value]
    lines = []
    for item in value or []:
        text = ' '.join(str(item).split())
        if text and text not in lines:
            lines.append(text)
    return lines


def _usage(brief):
    return str(brief.get('usage') or '').strip()


def _existing_inset(brief):
    return str(brief.get('existing_inset') or '').strip()


def _color_chips(brief):
    return str(brief.get('color_chips') or '').strip()


def _staging(count, usage):
    """有使用场景时换人物方向；没有人时换商品摆放。都不照抄参考图构图。"""
    table = USAGE_STAGING if usage else STAGING
    return [table[index] for index in range(count)]


def _corner_line(brief, index, points, usage, existing_inset):
    """整张图已是使用场景，或角落已有小图时，不再新加角标。"""
    if usage:
        return (
            'Do not add a corner inset, picture-in-picture, or extra usage thumbnail. '
            'The usage scene is already the main picture.'
        )
    if existing_inset:
        return (
            f'Keep this existing corner inset small: {existing_inset}. '
            f'Do not enlarge it, crop into it, or turn it into the main picture. '
            f'The large hero stays the product. Do not add a second inset.'
        )
    scenes = _lines(brief.get('corner_scenes'))
    if index < len(scenes):
        scene = scenes[index]
    elif points:
        scene = f'the product in use, showing {points[index % len(points)]}'
    else:
        scene = 'the product being used for its real purpose'
    corner = 'top-left' if index % 2 == 0 else 'top-right'
    return (
        f'Add one small usage inset in the {corner} corner only. '
        f'The inset is about one fifth of the frame width and shows: {scene}. '
        f'The large hero area contains the product only, with no person in that area. '
        f'The inset is not an extra product and does not change the hero count. '
        f'Do not put this inset in any other corner.'
    )


def _scene_rules(usage):
    if usage:
        return (
            f'{PRODUCT_RULES} '
            f'Usage that must appear in every frame: {usage}. '
            f'Keep this same activity and the same kind of person shown in the reference. '
            f'Do not remove the person. Do not add a second person. '
            f'Change the direction they face, which side they lie on, and where the product sits. '
            f'The product keeps its own shape, color, pattern, and count while the pose changes. '
            f'Make the new pose obviously different from the reference photo.'
        )
    hero = (
        'The large hero is the product itself and fills about 85% of the frame. '
        'Do not replace the hero with a person or with a magnified corner inset. '
    )
    return (
        f'{PRODUCT_RULES} {hero}'
        f'Move and rotate the intact product by a large, obvious amount. '
        f'This frame must not be the same arrangement as the reference or as the other frames.'
    )


def _chip_lock(brief):
    chips = _color_chips(brief)
    if not chips:
        return ''
    return (
        f'Color swatch lock: keep these swatches visible on every frame: {chips}. '
        f'Keep the same corner, the same count, and the same colors. '
        f'Do not drop, cover, recolor, or remove them. '
        f'These swatches stay even though the rest of the image has no extra text.'
    )


def _quantity_lock(items):
    if items:
        return (
            f'Quantity lock: draw exactly these objects and these counts: {"; ".join(items)}. '
            f'Do not omit any listed piece. Do not show only the largest piece. '
            f'Do not draw a second copy, a pair, a mirror, or any extra product that was not counted.'
        )
    return (
        'Quantity lock: draw exactly one product. '
        'The original shows one item, so this frame shows one item. '
        'Do not draw a second copy, a pair, a mirror, or two of the same product.'
    )


def _shape_lock(brief):
    shape = str(brief.get('shape') or '').strip() or (
        'the original silhouette, edges, and parts'
    )
    return (
        f'Shape lock: keep this geometry undistorted and identical to the reference: {shape}. '
        f'Do not warp, bend, melt, twist, stretch, squash, dent, or redraw the product. '
        f'Do not turn a special silhouette into a simpler shape. '
        f'Do not deform it to show a selling point.'
    )


def _selling_points(brief):
    """使用场景先保留，然后是文案卖点和图片里的新卖点。"""
    points = []
    usage = _usage(brief)
    if usage:
        points.append(usage)
    for key in ('listing_points', 'discovered_points', 'selling_points'):
        for line in _lines(brief.get(key)):
            if line not in points:
                points.append(line)
    return points


def _size_lock(brief):
    dimensions = str(brief.get('dimensions') or '').strip() or (
        'the same length, width, thickness, and silhouette as the original product'
    )
    return (
        f'Size lock: dimensions that must stay identical: {dimensions}. '
        f'Do not enlarge, shrink, stretch, squash, or crop it. '
        f'Do not fold it smaller or spread it larger. '
        f'Keep the same aspect ratio, thickness, and pattern scale. '
        f'It still occupies about 85% of the square frame.'
    )


def _color_lock(colors):
    return (
        f'Color lock: the dye colors are {colors}. '
        f'Exact colors, part by part: {colors}. '
        f'These are the product colors, not a lighting tint. '
        f'No color difference between frames. '
        f'Do not shift hue, saturation, brightness, or white balance. '
        f'Do not make any part lighter, darker, warmer, cooler, more vivid, or washed out. '
        f'Do not recolor a panel, stripe, print, or underside.'
    )


def build_prompts(brief, count):
    """同一产品外观不变，每张主图的摆放和动作都不一样。"""
    brief = brief or {}
    count = max(1, min(MAX_SLOTS, int(count)))
    appearance = str(brief.get('appearance_en') or '').strip() or 'the product described by the listing'
    colors = _join(brief.get('colors')) or 'the original product colors, with no color difference'
    items = _lines(brief.get('items'))
    identity = (
        f'{_quantity_lock(items)} '
        f'{_shape_lock(brief)} '
        f'{_size_lock(brief)} '
        f'{_color_lock(colors)} '
        f'Appearance that must stay identical: {appearance} '
        f'Materials: {_join(brief.get("materials")) or "as described"}. '
        f'Structure: {str(brief.get("structure") or "").strip() or "as described"}. '
        f'Do not change: {_join(brief.get("must_keep")) or "count, shape, size, and color"}.'
    )
    usage = _usage(brief)
    existing_inset = _existing_inset(brief)
    points = _selling_points(brief)
    catalog = ''
    if points:
        if existing_inset and not usage:
            who = (
                'A person inside a corner inset stays inside that small inset. '
                'The hero remains the product. '
            )
        elif usage:
            who = 'Keep the person using the product in the main picture. '
        else:
            who = ''
        catalog = (
            f'Selling points already on this product, from the listing and the reference image: '
            f'{"; ".join(points)}. '
            f'{who}'
            f'Do not invent a new feature, and do not deform, recolor, or duplicate the product. '
        )
    chips = _chip_lock(brief)
    layout = str(brief.get('original_layout') or '').strip()
    avoid = f'Do not repeat this reference arrangement: {layout}. ' if layout else ''
    if existing_inset and not usage:
        ending = 'the hero is still the product, the corner inset stays small, and every color swatch is still visible.'
    elif usage:
        ending = 'the person using the product is still in the main picture.'
    else:
        ending = 'the large hero area is still the product only.'
    prompts = []
    for index, (placement, camera) in enumerate(_staging(count, usage)):
        frame_no = index + 1
        point = points[index % len(points)] if points else ''
        reveal = (
            f'This frame still shows this existing selling point: {point}. '
            if point else ''
        )
        corner = _corner_line(brief, index, points, usage, existing_inset)
        prompts.append(
            f'{_scene_rules(usage)} {identity} {chips}{catalog}{reveal}{avoid}{corner} '
            f'This is frame {frame_no} of {count} for the same ASIN. '
            f'It must not be an identical or near-identical picture to the reference '
            f'or to any other frame in this set. '
            f'Unique layout for frame {frame_no}: {placement}. Camera: {camera}. '
            f'Checklist for frame {frame_no}: same product silhouette and colors as the reference, '
            f'exact hero count, no second product, no deformation, no color cast, '
            f'the reference arrangement is not copied, '
            f'this layout is different from every other frame, '
            f'and {ending}'
        )
    return prompts
