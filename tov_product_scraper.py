from curl_cffi import requests
import json
import re
import sys
import html as html_lib
from datetime import datetime, timezone
from parsel import Selector


# TOV Furniture product page me cookies ki zaroorat nahi hai, sirf normal browser headers
headers = {
    'accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/jxl,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7',
    'accept-language': 'en-US,en;q=0.9',
    'cache-control': 'no-cache',
    'pragma': 'no-cache',
    'upgrade-insecure-requests': '1',
    'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36',
}


def Requests(url):
    response = None
    try:
        response = requests.get(
            url,
            headers=headers,
            impersonate="chrome",    # browser jaisa TLS fingerprint (429 se bachne ke liye)
            allow_redirects=False,   # sirf ek hi request, redirect follow nahi karna
        )
    except Exception as e:
        print("no response !", e)
    return response


# --------------------------------------------------------------------------- #
# URL ko saaf karna: product handle aur variant nikalna
# --------------------------------------------------------------------------- #

def get_target_url(raw_url):
    raw_url = (raw_url or "").strip().strip('"').strip("'")
    if not raw_url:
        return None, None, None

    if "://" not in raw_url:
        raw_url = "https://" + raw_url

    if "tovfurniture.com" in raw_url:
        host = "tovfurniture.com"
    else:
        host = raw_url.split("://", 1)[1].split("/", 1)[0].lower()

    # https://tovfurniture.com/products/moon-twin-bed?variant=123
    match = re.search(r"/products/([^/?#]+)", raw_url)
    if not match:
        return None, None, None

    handle = match.group(1)
    handle = re.sub(r"\.(json|js|xml)$", "", handle, flags=re.I)

    variant = None
    v_match = re.search(r"[?&]variant=(\d+)", raw_url)
    if v_match:
        variant = v_match.group(1)

    fetch_url = f"https://{host}/products/{handle}"
    if variant:
        fetch_url += f"?variant={variant}"

    return fetch_url, handle, variant


# --------------------------------------------------------------------------- #
# Chhote helpers
# --------------------------------------------------------------------------- #

def fix_mojibake(value):
    # kuch metafields me UTF-8 double encode hota hai (â€™ -> ’)
    if not value or not any(x in value for x in ("â€", "Ã", "Â")):
        return value
    try:
        return value.encode("cp1252").decode("utf-8")
    except Exception:
        return value


def clean_text(value):
    if value is None:
        return ""
    value = fix_mojibake(html_lib.unescape(str(value)))
    value = value.replace("\xa0", " ")
    return re.sub(r"\s+", " ", value).strip()


def strip_html(value):
    if not value:
        return ""
    value = re.sub(r"<script\b.*?</script>", " ", value, flags=re.S | re.I)
    value = re.sub(r"<style\b.*?</style>", " ", value, flags=re.S | re.I)
    value = re.sub(r"<br\s*/?>", " ", value, flags=re.I)
    value = re.sub(r"<[^>]+>", " ", value)
    return clean_text(value)


def node_text(node):
    # parsel node ke andar ka saara text ek line me
    parts = [t.strip() for t in node.xpath(".//text()").getall() if t.strip()]
    return clean_text(" ".join(parts))


def cents_to_money(value):
    if value in (None, ""):
        return None
    try:
        return round(float(value) / 100.0, 2)
    except Exception:
        return None


def to_float(value):
    if value in (None, ""):
        return None
    try:
        return float(value)
    except Exception:
        return None


def to_int(value):
    if value in (None, ""):
        return None
    try:
        return int(float(value))
    except Exception:
        return None


def normalize_image_url(src):
    if not src:
        return None
    src = html_lib.unescape(str(src)).strip()
    if src.startswith("//"):
        return "https:" + src
    if src.startswith("/"):
        return "https://tovfurniture.com" + src
    return src


def extract_balanced_json(text, start_brace):
    # '{' se shuru hokar matching '}' tak JSON nikalta hai
    if start_brace < 0 or start_brace >= len(text) or text[start_brace] != "{":
        return None
    depth = 0
    in_string = False
    escape = False
    for i in range(start_brace, len(text)):
        ch = text[i]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
        else:
            if ch == '"':
                in_string = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start_brace:i + 1])
                    except Exception:
                        return None
    return None


# --------------------------------------------------------------------------- #
# Page ke andar embedded data nikalna (ek hi HTML response se)
# --------------------------------------------------------------------------- #

def extract_json_by_type(selector, schema_type):
    """JSON-LD script me se diya gaya @type wala block return karta hai."""
    scripts = selector.xpath('//script[@type="application/ld+json"]/text()').getall()

    for script in scripts:
        try:
            data = json.loads(script.strip())
        except Exception:
            continue

        if isinstance(data, dict) and data.get("@type") == schema_type:
            return data

    return None


def extract_embedded_product(html_text):
    """Page HTML me Shopify ka poora product JSON embedded hota hai (Smile/Afterpay/Swym snippet me)."""
    anchors = (
        "targetProduct: JSON.parse(JSON.stringify(",
        "var afterpay_product =",
        "window.SwymProductInfo.product =",
        '"product": JSON.parse(',
        "window.productJson =",
    )

    for anchor in anchors:
        pos = html_text.find(anchor)
        if pos == -1:
            continue
        start = html_text.find("{", pos + len(anchor) - 1)
        if start == -1:
            continue
        data = extract_balanced_json(html_text, start)
        if isinstance(data, dict) and isinstance(data.get("variants"), list) and data.get("variants"):
            return data

    # Fallback: <script type="application/json"> ke andar product ya variants list
    for block in re.findall(
        r'<script[^>]*type=["\']application/json["\'][^>]*>(.*?)</script>',
        html_text,
        flags=re.S | re.I,
    ):
        block = block.strip()
        if block.startswith("{"):
            try:
                data = json.loads(block)
            except Exception:
                continue
            if isinstance(data, dict):
                product = data.get("product") if isinstance(data.get("product"), dict) else data
                if isinstance(product.get("variants"), list) and product.get("variants"):
                    return product
        elif block.startswith("["):
            try:
                data = json.loads(block)
            except Exception:
                continue
            if isinstance(data, list) and data and isinstance(data[0], dict) and "price" in data[0]:
                return {"variants": data}

    return None


def extract_analytics_meta(html_text):
    """ShopifyAnalytics ka `var meta = {...};` object."""
    pos = html_text.find("var meta = ")
    if pos == -1:
        return {}
    start = html_text.find("{", pos)
    data = extract_balanced_json(html_text, start)
    return data if isinstance(data, dict) else {}


def extract_meta_content(selector, key):
    return selector.xpath(f'//meta[@property="{key}" or @name="{key}"]/@content').get()


# --------------------------------------------------------------------------- #
# Page sections (parsel Selector se)
# --------------------------------------------------------------------------- #

def extract_why_love_it(selector):
    """'Why You'll Love It' section ki bullets aur description."""
    result = {}
    bullets = []
    for li in selector.xpath('//li[contains(@class, "why-love-it-combined__item")]'):
        text = clean_text(li.xpath("string(.)").get())
        if text:
            bullets.append(text)
    if bullets:
        result["highlights"] = bullets

    desc = selector.xpath('//div[contains(@class, "why-love-it-combined__desc")]')
    if desc:
        text = clean_text(desc[0].xpath("string(.)").get())
        if text:
            result["description"] = text
    return result


def extract_details(selector):
    """Details accordion: Specifications, Materials, Features, Assembly."""
    specs = {}
    details_block = selector.xpath('//div[contains(@class, "pdp-block--details")]')
    if not details_block:
        return specs

    for heading in details_block.xpath('.//h2[contains(@class, "pdp-spec-heading")]'):
        heading_name = clean_text(heading.xpath("string(.)").get())
        if not heading_name:
            continue

        body = heading.xpath('following-sibling::div[contains(@class, "product_details")][1]')
        items = []
        for li in body.xpath(".//li"):
            text = clean_text(li.xpath("string(.)").get())
            if text:
                items.append(text)

        paras = []
        for p in body.xpath(".//p"):
            text = clean_text(p.xpath("string(.)").get())
            if text and "prop 65" not in text.lower() and "learn more about" not in text.lower():
                paras.append(text)

        # items me "Label: Value" ho to key/value pair banao, warna simple list
        pairs = []
        all_pairs = True
        for item in items:
            m = re.match(r"^([^:]{1,60}):\s*(.+)$", item)
            if m:
                pairs.append((m.group(1).strip(), m.group(2).strip()))
            else:
                all_pairs = False
                pairs.append(item)

        if pairs and all_pairs:
            entry = {}
            for k, v in pairs:
                entry[k] = v
            if paras:
                entry["Notes"] = " ".join(paras)
            specs[heading_name] = entry
        elif pairs:
            entry = {"items": [x if isinstance(x, str) else f"{x[0]}: {x[1]}" for x in pairs]}
            if paras:
                entry["Notes"] = " ".join(paras)
            specs[heading_name] = entry
        elif paras:
            specs[heading_name] = paras[0] if len(paras) == 1 else paras
        else:
            text = clean_text(body.xpath("string(.)").get()) if body else ""
            if text:
                specs[heading_name] = text

    return specs


def extract_dimensions(selector):
    """Dimensions section: product measurements + package dimensions."""
    dimensions = {}
    package = {}

    block = selector.xpath('//div[contains(@class, "pdp-block--dimension_and_weight")]')
    if not block:
        return dimensions, package

    # Overall Dimensions / Weight / Leg Height / Bed Dimensions etc.
    for group in block.xpath('.//div[contains(@class, "dimension-group")]'):
        strong = group.xpath("./strong")
        if not strong:
            continue
        title = clean_text(strong[0].xpath("string(.)").get())
        if not title:
            continue

        spans = []
        for span in group.xpath(".//span"):
            text = clean_text(span.xpath("string(.)").get())
            if text:
                spans.append(text)

        has_labels = False
        for s in spans:
            if s.endswith(":") or (":" in s and len(s.split(":", 1)[0]) <= 30):
                has_labels = True
                break

        if has_labels:
            value = {}
            current_key = None
            for s in spans:
                if s.endswith(":"):
                    current_key = s[:-1].strip()
                elif ":" in s and current_key is None:
                    k, v = s.split(":", 1)
                    value[k.strip()] = v.strip()
                elif current_key is not None:
                    value[current_key] = s
                    current_key = None
                else:
                    value[s] = True
            dimensions[title] = value
        else:
            dimensions[title] = spans[0] if len(spans) == 1 else spans

    # Package Dimensions: <h2>Package Dimensions</h2> ke baad <p> me box lines
    for heading in block.xpath('.//h2[contains(@class, "pdp-spec-heading")]'):
        if clean_text(heading.xpath("string(.)").get()).lower() != "package dimensions":
            continue
        p = heading.xpath("following-sibling::p[1]")
        if not p:
            continue
        lines = [clean_text(t) for t in p[0].xpath(".//text()").getall()]
        lines = [x for x in lines if x]
        if lines:
            package = {"lines": lines, "text": " ".join(lines)}
            boxes = [x for x in lines if re.search(r'\d+(\.\d+)?\s*["”]?\s*x\s*\d+', x, flags=re.I)]
            if boxes:
                package["boxes"] = boxes
            w_match = re.search(r"Weight:\s*([\d.]+\s*\w+)", " ".join(lines), flags=re.I)
            if w_match:
                package["weight"] = w_match.group(1)

    return dimensions, package


def extract_care(selector):
    """Care accordion ki bullets."""
    care = []
    block = selector.xpath('//div[contains(@class, "pdp-block--care")]')
    if not block:
        return care
    for li in block.xpath('.//div[contains(@class, "care-bullets")]//li'):
        text = clean_text(li.xpath("string(.)").get())
        if text:
            care.append(text)
    return care


def extract_stock_text(selector):
    """'In stock. Ships out in 1-3 days.' jaisa stock message."""
    stock_block = selector.xpath('//div[@id="product-stock-info"]')
    if stock_block:
        for cls in ("huury_up", "inventory-expected"):
            el = stock_block.xpath(f'.//*[contains(@class, "{cls}")]')
            if el:
                text = clean_text(el[0].xpath("string(.)").get())
                if text:
                    return text
    return None


def extract_breadcrumbs(breadcrumb_data):
    breadcrumbs = []
    if not breadcrumb_data:
        return breadcrumbs
    for entry in breadcrumb_data.get("itemListElement", []):
        item = entry.get("item", {})
        if isinstance(item, dict):
            breadcrumbs.append({
                "name": item.get("name"),
                "link": item.get("@id") or item.get("url"),
            })
        elif isinstance(item, str):
            # is page me item sirf URL string hota hai, name entry me alag hota hai
            breadcrumbs.append({"name": entry.get("name"), "link": item})
        elif entry.get("name"):
            breadcrumbs.append({"name": entry.get("name"), "link": None})
    return breadcrumbs


# --------------------------------------------------------------------------- #
# Variants + product details banana
# --------------------------------------------------------------------------- #

def extract_ld_variant_info(group_data):
    """ProductGroup JSON-LD ke hasVariant se color/material/gtin/availability."""
    info_by_id = {}
    info_by_sku = {}
    if not group_data:
        return info_by_id, info_by_sku

    for item in group_data.get("hasVariant", []):
        offers = item.get("offers", {}) if isinstance(item.get("offers"), dict) else {}
        match = re.search(r"[?&]variant=(\d+)", str(item.get("@id", "")) + " " + str(offers.get("url", "")))
        info = {
            "gtin": item.get("gtin") or item.get("gtin13") or item.get("gtin12") or item.get("gtin14"),
            "color": item.get("color"),
            "material": item.get("material"),
            "availability": offers.get("availability"),
            "price": to_float(offers.get("price")),
            "currency": offers.get("priceCurrency"),
        }
        if match:
            info_by_id[match.group(1)] = info
        if item.get("sku"):
            info_by_sku[str(item["sku"])] = info
    return info_by_id, info_by_sku


def build_variant(variant, embedded, ld_info_by_id, ld_info_by_sku, currency):
    variant_id = variant.get("id")
    info = ld_info_by_id.get(str(variant_id)) or ld_info_by_sku.get(str(variant.get("sku") or "")) or {}

    price = cents_to_money(variant.get("price"))
    if price is None and info.get("price") is not None:
        price = info.get("price")

    compare_at = cents_to_money(variant.get("compare_at_price"))
    on_sale = bool(compare_at and price is not None and compare_at > price)
    discount = round((compare_at - price) / compare_at * 100.0, 2) if on_sale else 0

    option_values = variant.get("options")
    if not isinstance(option_values, list) or not option_values:
        option_values = [variant.get(k) for k in ("option1", "option2", "option3") if variant.get(k)]

    image = None
    featured = variant.get("featured_image")
    if isinstance(featured, dict):
        image = normalize_image_url(featured.get("src"))

    weight = variant.get("weight")
    weight_grams = weight if isinstance(weight, (int, float)) else None

    available = variant.get("available")
    if available is None and info.get("availability"):
        available = "InStock" in str(info.get("availability"))

    result = {
        "id": variant_id,
        "title": variant.get("title") or variant.get("public_title"),
        "name": variant.get("name") or f"{embedded.get('title')} - {variant.get('title')}",
        "sku": variant.get("sku"),
        "gtin": variant.get("barcode") or info.get("gtin"),
        "price": price,
        "currency": currency,
        "compare_at_price": compare_at if compare_at else None,
        "on_sale": on_sale,
        "discount_percent": discount,
        "available": available,
        "availability": "InStock" if available is True else ("OutOfStock" if available is False else info.get("availability")),
        "options": option_values,
        "color": info.get("color"),
        "material": info.get("material"),
        "weight_grams": weight_grams,
        "weight_lbs": round(weight_grams / 453.59237, 2) if weight_grams else None,
        "image": image,
    }
    return result


def build_product(raw_url, fetch_url, handle, url_variant, html_text, status_code):
    selector = Selector(text=html_text)

    # 1. JSON-LD blocks
    product_data = extract_json_by_type(selector, "Product") or {}
    group_data = extract_json_by_type(selector, "ProductGroup") or {}
    breadcrumb_data = extract_json_by_type(selector, "BreadcrumbList") or {}

    # 2. Embedded Shopify product JSON
    analytics = extract_analytics_meta(html_text)
    analytics_product = analytics.get("product", {}) if isinstance(analytics.get("product"), dict) else {}
    embedded = extract_embedded_product(html_text) or {}

    offers = product_data.get("offers", {})
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    if not isinstance(offers, dict):
        offers = {}

    # 3. Currency
    currency = offers.get("priceCurrency")
    if not currency:
        c_match = re.search(r"ShopifyAnalytics\.meta\.currency\s*=\s*['\"]([A-Za-z]{3})['\"]", html_text)
        if c_match:
            currency = c_match.group(1)
    if not currency:
        currency = extract_meta_content(selector, "og:price:currency")
    if not currency:
        currency = "USD"

    # 4. Variants
    ld_info_by_id, ld_info_by_sku = extract_ld_variant_info(group_data)

    raw_variants = embedded.get("variants") if isinstance(embedded.get("variants"), list) else []
    if not raw_variants and isinstance(analytics_product.get("variants"), list):
        raw_variants = analytics_product["variants"]

    variants = []
    for variant in raw_variants:
        if isinstance(variant, dict):
            variants.append(build_variant(variant, embedded, ld_info_by_id, ld_info_by_sku, currency))

    # 5. Selected variant
    selected_id = url_variant
    if not selected_id:
        offer_url = str(offers.get("url") or "")
        v_match = re.search(r"[?&]variant=(\d+)", offer_url)
        if v_match:
            selected_id = v_match.group(1)
    if not selected_id:
        selected_id = selector.xpath('//*[@data-tovhs-config]/@data-variant').get()

    selected_variant = None
    if selected_id:
        for v in variants:
            if str(v.get("id")) == str(selected_id):
                selected_variant = v
                break
    if selected_variant is None and variants:
        for v in variants:
            if v.get("available"):
                selected_variant = v
                break
        if selected_variant is None:
            selected_variant = variants[0]

    # 6. Basic product info
    name = (
        embedded.get("title")
        or product_data.get("name")
        or analytics_product.get("title")
        or extract_meta_content(selector, "og:title")
        or clean_text(selector.xpath("//title/text()").get())
    )
    name = clean_text(name)

    description = (
        clean_text(embedded.get("description"))
        or clean_text(product_data.get("description"))
        or clean_text(extract_meta_content(selector, "og:description"))
        or clean_text(extract_meta_content(selector, "description"))
        or None
    )

    brand_data = product_data.get("brand", {})
    brand = embedded.get("vendor") or analytics_product.get("vendor")
    if not brand:
        brand = brand_data.get("name") if isinstance(brand_data, dict) else brand_data

    rating_data = product_data.get("aggregateRating", {}) or {}
    rating = to_float(rating_data.get("ratingValue"))
    review_count = to_int(rating_data.get("reviewCount") or rating_data.get("ratingCount"))

    sku = (selected_variant or {}).get("sku") or product_data.get("sku")
    if not sku and isinstance(analytics_product.get("variants"), list) and analytics_product["variants"]:
        first = analytics_product["variants"][0]
        if isinstance(first, dict):
            sku = first.get("sku")
    gtin = (
        (selected_variant or {}).get("gtin")
        or product_data.get("gtin")
        or product_data.get("gtin13")
        or product_data.get("gtin12")
        or product_data.get("gtin14")
    )

    # 7. Price
    if selected_variant and selected_variant.get("price") is not None:
        price = selected_variant["price"]
    elif offers.get("price") is not None:
        price = to_float(offers.get("price"))
    else:
        price = cents_to_money(embedded.get("price"))

    variant_prices = [v["price"] for v in variants if isinstance(v.get("price"), (int, float))]
    price_min = cents_to_money(embedded.get("price_min"))
    price_max = cents_to_money(embedded.get("price_max"))
    if price_min is None and variant_prices:
        price_min = min(variant_prices)
    if price_max is None and variant_prices:
        price_max = max(variant_prices)

    compare_at = (selected_variant or {}).get("compare_at_price")
    if compare_at is None:
        compare_at = cents_to_money(embedded.get("compare_at_price"))
        if compare_at == 0:
            compare_at = None
    on_sale = bool(compare_at and price is not None and compare_at > price)
    discount_percent = round((compare_at - price) / compare_at * 100.0, 2) if on_sale else 0

    # 8. Images
    images = []
    for img in embedded.get("images") or []:
        if isinstance(img, str):
            url = normalize_image_url(img)
        elif isinstance(img, dict):
            url = normalize_image_url(img.get("src"))
        else:
            url = None
        if url and url not in images:
            images.append(url)
    if not images:
        og_image = extract_meta_content(selector, "og:image") or extract_meta_content(selector, "twitter:image")
        if og_image:
            images.append(normalize_image_url(og_image))

    featured_image = normalize_image_url(embedded.get("featured_image"))
    if not featured_image and images:
        featured_image = images[0]

    # 9. Tags
    tags = embedded.get("tags")
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]
    elif not isinstance(tags, list):
        tags = []

    # 10. Options (Color etc.)
    option_names = []
    for opt in embedded.get("options") or []:
        if isinstance(opt, dict) and opt.get("name"):
            option_names.append(opt["name"])
        elif isinstance(opt, str) and opt:
            option_names.append(opt)

    options = []
    if option_names:
        for idx, opt_name in enumerate(option_names[:3], start=1):
            values = []
            for variant in raw_variants:
                if not isinstance(variant, dict):
                    continue
                value = variant.get(f"option{idx}")
                if value is None and isinstance(variant.get("options"), list) and len(variant["options"]) >= idx:
                    value = variant["options"][idx - 1]
                if value and value not in values:
                    values.append(value)
            options.append({"name": opt_name, "values": values})

    colors = []
    for opt in options:
        if opt["name"].lower() == "color":
            colors = opt["values"]

    # 11. Breadcrumbs + category
    breadcrumbs = extract_breadcrumbs(breadcrumb_data)
    category_path = []
    for crumb in breadcrumbs:
        crumb_name = clean_text(crumb.get("name") or "")
        crumb_link = str(crumb.get("link") or "")
        if not crumb_name or crumb_name.lower() in ("home", "shop", "products"):
            continue
        if "/products/" in crumb_link:
            continue
        category_path.append(crumb_name)
    category = category_path[-1] if category_path else None

    # 12. Page sections
    why = extract_why_love_it(selector)
    details_data = extract_details(selector)
    dimensions, package_dimensions = extract_dimensions(selector)
    care = extract_care(selector)
    stock_text = extract_stock_text(selector)

    sections = {}
    if why:
        sections["why_youll_love_it"] = why

    details_block = selector.xpath('//div[contains(@class, "pdp-block--details")]')
    if details_block:
        sections["details_text"] = re.sub(r"^Details\s*", "", node_text(details_block[0]))
    dims_block = selector.xpath('//div[contains(@class, "pdp-block--dimension_and_weight")]')
    if dims_block:
        sections["dimensions_text"] = re.sub(r"^Dimensions\s*", "", node_text(dims_block[0]))
    care_block = selector.xpath('//div[contains(@class, "pdp-block--care")]')
    if care_block:
        sections["care_text"] = re.sub(r"^Care\s*", "", node_text(care_block[0]))

    # 13. Stock / availability
    in_stock = (selected_variant or {}).get("available")
    if in_stock is None and offers.get("availability"):
        in_stock = "InStock" in str(offers.get("availability"))
    availability = "InStock" if in_stock is True else ("OutOfStock" if in_stock is False else offers.get("availability"))

    # 14. Canonical URL
    canonical = selector.xpath('//link[@rel="canonical"]/@href').get()
    if not canonical:
        canonical = f"https://tovfurniture.com/products/{handle}"

    product = {
        "name": name,
        "price": price,
        "currency": currency,
        "price_min": price_min,
        "price_max": price_max,
        "price_varies": bool(price_min is not None and price_max is not None and price_max > price_min),
        "compare_at_price": compare_at,
        "on_sale": on_sale,
        "discount_percent": discount_percent,
        "rating": rating,
        "review_count": review_count,
        "reviews": {
            "rating": rating,
            "count": review_count,
            "scale": 5,
            "provider": "Yotpo" if "yotpo" in html_text.lower() else None,
        },
        "in_stock": in_stock,
        "availability": availability,
        "stock_status_text": stock_text,
        "sku": sku,
        "gtin": gtin,
        "brand": brand,
        "vendor": embedded.get("vendor") or analytics_product.get("vendor"),
        "product_type": embedded.get("type") or analytics_product.get("type"),
        "category": category,
        "category_path": category_path,
        "handle": embedded.get("handle") or analytics_product.get("handle") or handle,
        "product_id": embedded.get("id") or analytics_product.get("id") or product_data.get("@id"),
        "url": canonical,
        "description": description,
        "highlights": why.get("highlights", []),
        "tags": tags,
        "options": options,
        "colors": colors,
        "selected_variant": selected_variant,
        "variants": variants,
        "variant_count": len(variants),
        "images": images,
        "featured_image": featured_image,
        "image_count": len(images),
        "specifications": details_data,
        "dimensions": dimensions,
        "package_dimensions": package_dimensions,
        "care": care,
        "sections": sections,
        "breadcrumbs": breadcrumbs,
        "published_at": embedded.get("published_at"),
        "created_at": embedded.get("created_at"),
        "source_url": raw_url,
        "request_url": fetch_url,
        "http_status": status_code,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    return product


# --------------------------------------------------------------------------- #
# Output: har data point {"name", "value", "description"} me (data kabhi key nahi)
# --------------------------------------------------------------------------- #

FIELD_DESCRIPTIONS = {
    "name": "Product name",
    "price": "Price of the selected variant in the store currency",
    "currency": "Store currency code (ISO 4217)",
    "price_min": "Lowest variant price",
    "price_max": "Highest variant price",
    "price_varies": "Whether the price differs between variants",
    "compare_at_price": "Original/list price of the selected variant before discount (null if not on sale)",
    "on_sale": "Whether the selected variant is discounted below its compare-at price",
    "discount_percent": "Discount percentage off the compare-at price for the selected variant",
    "rating": "Average customer rating out of 5",
    "review_count": "Total number of customer reviews",
    "reviews": "Review summary embedded in the product page",
    "in_stock": "Whether the selected variant is in stock",
    "availability": "Schema.org availability value for the selected variant",
    "stock_status_text": "Stock / shipping message shown on the product page",
    "sku": "SKU of the selected variant",
    "gtin": "GTIN/barcode of the selected variant",
    "brand": "Brand name",
    "vendor": "Vendor name",
    "product_type": "Shopify product type",
    "category": "Product category (last category breadcrumb)",
    "category_path": "Category breadcrumb path (from broadest to most specific)",
    "handle": "Shopify product handle (URL slug)",
    "product_id": "Shopify product ID",
    "url": "Canonical product URL",
    "description": "Product description text",
    "highlights": "Key selling points from the 'Why You'll Love It' section",
    "tags": "Shopify product tags (including collection/category tags)",
    "options": "Variant options (e.g. Color) and their possible values",
    "colors": "Available color values",
    "selected_variant": "Variant currently selected for the requested URL",
    "variants": "All available variants with per-variant price, SKU, stock, weight and image",
    "variant_count": "Number of product variants",
    "images": "All product image URLs",
    "featured_image": "Primary product image URL",
    "image_count": "Number of product images",
    "specifications": "Product Details section grouped by heading (Specifications, Materials, Features, Assembly); each detail is a name/value/description object",
    "dimensions": "Product dimensions and weight from the Dimensions section",
    "package_dimensions": "Packaging / shipping dimensions and package weight",
    "care": "Care instructions shown on the product page",
    "sections": "Text of the product page sections (Why You'll Love It, Details, Dimensions, Care)",
    "breadcrumbs": "Breadcrumb navigation trail",
    "published_at": "Product publish timestamp",
    "created_at": "Product creation timestamp",
    "source_url": "URL passed to the script",
    "request_url": "Exact URL that was fetched (the single HTTP request)",
    "http_status": "HTTP status code of the single request",
    "fetched_at": "Timestamp when the page was fetched (UTC)",
}

VARIANT_DESCRIPTIONS = {
    "id": "Variant ID",
    "title": "Variant option title",
    "name": "Full variant name",
    "sku": "Variant SKU",
    "gtin": "Variant GTIN/barcode",
    "price": "Variant price",
    "currency": "Currency code",
    "compare_at_price": "Variant original price before discount (null if none)",
    "on_sale": "Whether the variant is discounted",
    "discount_percent": "Discount percentage off the compare-at price",
    "available": "Whether the variant is in stock",
    "availability": "Schema.org availability value",
    "options": "Selected option values for this variant",
    "color": "Variant color",
    "material": "Variant material",
    "weight_grams": "Shipping weight in grams",
    "weight_lbs": "Shipping weight in pounds",
    "image": "Variant image URL",
}

OPTION_DESCRIPTIONS = {
    "name": "Option name (e.g. Color)",
    "values": "Possible values for this option",
}

REVIEW_DESCRIPTIONS = {
    "rating": "Average customer rating out of 5",
    "count": "Total number of customer reviews",
    "scale": "Maximum rating scale",
    "provider": "Reviews widget provider embedded in the page",
}

BREADCRUMB_DESCRIPTIONS = {
    "name": "Breadcrumb label",
    "link": "Breadcrumb URL",
}


def _entry(name, value, description):
    return {"name": name, "value": value, "description": description}


def _variant_entries(variant, which):
    if not isinstance(variant, dict):
        return []
    entries = []
    for k, v in variant.items():
        desc = VARIANT_DESCRIPTIONS.get(k, k.replace("_", " ").capitalize())
        entries.append(_entry(k, v, f"{which}: {desc}"))
    return entries


def _option_entries(options):
    entries = []
    for opt in options or []:
        if isinstance(opt, dict):
            entries.append([
                _entry(k, v, OPTION_DESCRIPTIONS.get(k, k.replace("_", " ").capitalize()))
                for k, v in opt.items()
            ])
    return entries


def _review_entries(reviews):
    entries = []
    for k, v in (reviews or {}).items():
        entries.append(_entry(k, v, REVIEW_DESCRIPTIONS.get(k, k.replace("_", " ").capitalize())))
    return entries


def _spec_entries(specs):
    # Assembly: {"No. of people needed": "3 people"} -> name/value/description object
    entries = []
    for heading, body in (specs or {}).items():
        if isinstance(body, dict):
            items_list = body.get("items")
            if isinstance(items_list, list):
                desc = f"{heading} listed in the Details section"
                if body.get("Notes"):
                    desc += f". Notes: {body.get('Notes')}"
                entries.append(_entry(heading, items_list, desc))
            else:
                sub = []
                for k, v in body.items():
                    sub.append(_entry(k, v, f"{heading} detail from the Details section"))
                entries.append(_entry(heading, sub, f"{heading} information from the Details section"))
        elif isinstance(body, list):
            entries.append(_entry(heading, body, f"{heading} list from the Details section"))
        elif body is not None:
            entries.append(_entry(heading, body, f"{heading} information from the Details section"))
    return entries


def _dimension_entries(dimensions):
    entries = []
    for title, value in (dimensions or {}).items():
        if isinstance(value, dict):
            sub = []
            for k, v in value.items():
                sub.append(_entry(k, v, f"{title} - {k}"))
            entries.append(_entry(title, sub, "Product dimension group from the Dimensions section"))
        else:
            entries.append(_entry(title, value, "Product dimension from the Dimensions section"))
    return entries


def _package_entries(package):
    entries = []
    for k, v in (package or {}).items():
        if k == "lines":
            entries.append(_entry("Package Dimensions", v, "Package dimensions / box details / package weight lines"))
        elif k == "boxes":
            entries.append(_entry("Boxes", v, "Individual package box measurements"))
        elif k == "weight":
            entries.append(_entry("Package Weight", v, "Total shipping package weight"))
        elif k == "text":
            continue
        else:
            entries.append(_entry(k, v, k.replace("_", " ").capitalize()))
    return entries


def _section_entries(sections):
    entries = []
    for k, v in (sections or {}).items():
        if k == "why_youll_love_it" and isinstance(v, dict):
            for kk, vv in v.items():
                if kk == "highlights":
                    entries.append(_entry("Why You'll Love It highlights", vv, "Selling point bullets from the Why You'll Love It section"))
                elif kk == "description":
                    entries.append(_entry("Why You'll Love It description", vv, "Descriptive text from the Why You'll Love It section"))
                else:
                    entries.append(_entry(kk, vv, "Content from the Why You'll Love It section"))
        elif k == "details_text":
            entries.append(_entry("Details text", v, "Plain-text content of the product Details section"))
        elif k == "dimensions_text":
            entries.append(_entry("Dimensions text", v, "Plain-text content of the product Dimensions section"))
        elif k == "care_text":
            entries.append(_entry("Care text", v, "Plain-text content of the product Care section"))
        else:
            entries.append(_entry(k, v, k.replace("_", " ").capitalize()))
    return entries


def _breadcrumb_entries(breadcrumbs):
    entries = []
    for crumb in breadcrumbs or []:
        if isinstance(crumb, dict):
            entries.append([
                _entry(k, v, BREADCRUMB_DESCRIPTIONS.get(k, k.capitalize()))
                for k, v in crumb.items()
            ])
    return entries


def format_output(product):
    """Product dict ko [{"name": ..., "value": ..., "description": ...}, ...] me badalta hai."""
    ordered_keys = [
        "name", "price", "currency", "price_min", "price_max", "price_varies",
        "compare_at_price", "on_sale", "discount_percent",
        "rating", "review_count", "reviews",
        "in_stock", "availability", "stock_status_text",
        "sku", "gtin", "brand", "vendor", "product_type", "category", "category_path",
        "handle", "product_id", "url", "description", "highlights", "tags",
        "options", "colors", "selected_variant", "variants", "variant_count",
        "images", "featured_image", "image_count",
        "specifications", "dimensions", "package_dimensions", "care", "sections",
        "breadcrumbs", "published_at", "created_at",
        "source_url", "request_url", "http_status", "fetched_at",
    ]

    output = []
    for key in ordered_keys:
        if key not in product:
            continue
        value = product.get(key)
        desc = FIELD_DESCRIPTIONS.get(key, key.replace("_", " ").capitalize())

        if key == "reviews" and isinstance(value, dict):
            value = _review_entries(value)
            desc = "Review summary embedded in the product page (Yotpo rating and review count)"
        elif key == "options" and isinstance(value, list):
            value = _option_entries(value)
        elif key == "selected_variant" and isinstance(value, dict):
            value = _variant_entries(value, "Selected variant")
        elif key == "variants" and isinstance(value, list):
            value = [_variant_entries(v, f"Variant {i + 1}") for i, v in enumerate(value) if isinstance(v, dict)]
        elif key == "specifications" and isinstance(value, dict):
            value = _spec_entries(value)
        elif key == "dimensions" and isinstance(value, dict):
            value = _dimension_entries(value)
        elif key == "package_dimensions" and isinstance(value, dict):
            value = _package_entries(value)
        elif key == "sections" and isinstance(value, dict):
            value = _section_entries(value)
        elif key == "breadcrumbs" and isinstance(value, list):
            value = _breadcrumb_entries(value)

        output.append(_entry(key, value, desc))
    return output


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def main():
    try:
        if len(sys.argv) > 1:
            raw_url = " ".join(sys.argv[1:]).strip()
        elif not sys.stdin.isatty():
            raw_url = sys.stdin.readline().strip()
        else:
            raw_url = input("Paste product URL: ").strip()

        fetch_url, handle, url_variant = get_target_url(raw_url)
        if not fetch_url:
            print("Invalid product URL! Example: https://tovfurniture.com/products/moon-twin-bed")
            return

        # ---- sirf yahan ek request hoti hai ----
        response = Requests(fetch_url)
        if response is None:
            print("No response from server!")
            return
        if response.status_code in (301, 302, 303, 307, 308):
            print(f"Redirect aaya hai (HTTP {response.status_code}) - ek request rule ke liye follow nahi kiya. Canonical URL try karo.")
            return
        if response.status_code != 200:
            print(f"Request failed! status = {response.status_code}")
            return

        html_text = response.text

        product = build_product(raw_url, fetch_url, handle, url_variant, html_text, response.status_code)
        output = format_output(product)

        if hasattr(sys.stdout, "reconfigure"):
            try:
                sys.stdout.reconfigure(encoding="utf-8")
            except Exception:
                pass
        print(json.dumps(output, indent=2, ensure_ascii=False))

    except Exception as e:
        print("[ERROR] :", e)


if __name__ == "__main__":
    main()
