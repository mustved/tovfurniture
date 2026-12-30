from curl_cffi import requests
import json
import re
from parsel import Selector
import time
import gzip


headers = {
    'Referer': 'https://tovfurniture.com/collections/beds?page=1',
    'Upgrade-Insecure-Requests': '1',
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36',
    'sec-ch-ua': '"Google Chrome";v="159", "Not/A)Brand";v="8", "Chromium";v="159"',
    'sec-ch-ua-mobile': '?0',
    'sec-ch-ua-platform': '"Windows"',
}

params = {
    'variant': '53188002611487',
}
def Requests(url):
    response=None
    try:
        response = requests.get(
        url,
        headers=headers,impersonate="chrome"
        )
    except:
        print("no response !")
    # print(response.status_code)
    return response


def clean_text(texts: list[str], sep: str = " ") -> str:
    """Join text fragments and normalize whitespace."""
    return re.sub(r"\s+", " ", sep.join(texts)).strip()


def extract_all_json_by_type(selector, schema_type) -> list[dict]:
    """Find and return all application/ld+json blocks matching @type == schema_type."""
    scripts = selector.xpath('//script[@type="application/ld+json"]/text()').getall()
    results = []

    for script in scripts:
        try:
            data = json.loads(script.strip())
        except json.JSONDecodeError:
            continue

        if isinstance(data, dict) and data.get("@type") == schema_type:
            results.append(data)

    return results


def extract_json_by_type(selector, schema_type) -> dict:
    """Find and return the first application/ld+json block matching @type == schema_type."""
    matches = extract_all_json_by_type(selector, schema_type)
    return matches[0] if matches else None

def main() -> dict:
    try:
        # res=Requests('https://tovfurniture.com/products/moon-twin-bed?variant=53188002611487')
        # res=Requests('https://tovfurniture.com/products/benito-concrete-indoor-outdoor-coffee-table?variant=53046417850655')
        res=Requests('https://tovfurniture.com/products/sierra-bed')
        assert res.status_code == 200,"response is not 200 !!"
        # with open("main_html.html", "r", encoding="utf-8") as f:
        #     res = f.read()

        selector = Selector(text=res.text)
        product_jsons = extract_all_json_by_type(selector, "Product")
        product_json = {}
        for pj in product_jsons:
            product_json.update(pj)
        aggregate_rating = product_json.get("aggregateRating") or {}

        product_group_json = extract_json_by_type(selector, "ProductGroup") or {}
        raw_variants = product_group_json.get("hasVariant") or ([product_json] if product_json else [])
        variants = []
        for variant in raw_variants:
            offers = variant.get("offers") or {}
            color = variant.get("color") or ""
            variant_name = (variant.get("name") or "").removesuffix(f" - {color}").strip() if color else variant.get("name")
            availability = offers.get("availability") or ""
            variants.append({
                "name": variant_name,
                "price": offers.get("price"),
                "currency": offers.get("priceCurrency"),
                "available": offers.get("availability"),
                "is_available": "instock" in availability.lower(),
                "gtin": variant.get("gtin"),
                "sku": variant.get("sku"),
                "color": color or None,
                "material": variant.get("material"),
            })

        breadcrumb_json = extract_json_by_type(selector, "BreadcrumbList") or {}
        breadcrumbs = [
            {
                "name": item.get("name"),
                "link": item.get("item"),
            }
            for item in (breadcrumb_json.get("itemListElement") or [])
        ]

        images = []
        seen_image_paths = set()
        for src in selector.xpath('//*[contains(@class, "product__media")]//img/@src').getall():
            if "cdn/shop/files/" not in src:
                continue
            url = f"https:{src}" if src.startswith("//") else src
            base_path = url.split("?")[0]
            if base_path not in seen_image_paths:
                seen_image_paths.add(base_path)
                images.append(url)

        assurances = []
        for row in selector.xpath('//*[contains(@class, "product-assurances__row")]'):
            raw_text = "".join(row.xpath('.//*[contains(@class, "product-assurances__text")]//text()').getall())
            text = re.sub(r"\s+", " ", raw_text).strip()
            text = re.sub(r"\s*Learn more\.?$", "", text, flags=re.IGNORECASE).strip()
            link = row.xpath('.//*[contains(@class, "product-assurances__text")]//a/@href').get()
            if text:
                assurances.append({"text": text, "link": link})

        care = [
            clean_text(li.xpath(".//text()").getall(), sep="")
            for li in selector.xpath('//*[contains(@class, "pdp-block--care")]//li')
        ]

        dim_block = (
            selector.xpath('//*[contains(@class, "pdp-block--dimension_and_weight")]')
            or selector.xpath('//*[contains(@class, "pdp-dimension-and-weight-accordion")]')
        )
        dimension_and_weight = []
        for group in dim_block.xpath('.//*[contains(@class, "dimension-group")]'):
            title = clean_text(group.xpath('./strong//text()').getall())
            items = [
                clean_text(m.xpath('.//text()').getall())
                for m in group.xpath('./*[contains(@class, "measurement-wrapper")]')
            ]
            items = [i for i in items if i]
            if title or items:
                dimension_and_weight.append({"title": title, "items": items})

        for section in dim_block.xpath(
            './/*[contains(@class, "inner_mf3") and not(contains(@class, "Product_dta"))]'
            '[.//*[self::h2 or self::h3 or contains(@class, "pdp-spec-heading")]]'
        ):
            title = clean_text(
                section.xpath('.//*[self::h2 or self::h3 or contains(@class, "pdp-spec-heading")]//text()').getall()
            )
            items = []
            content_nodes = section.xpath('.//*[contains(@class, "inner_mf3_texts")]') or section.xpath('.//p')
            for node_html in content_nodes.getall():
                for part in re.split(r"<br\s*/?>|</?(?:p|div|li)[^>]*>", node_html, flags=re.IGNORECASE):
                    line = clean_text(Selector(text=part).xpath('//text()').getall())
                    if line:
                        items.append(line)
            if title or items:
                dimension_and_weight.append({"title": title, "items": items})

        details_block = selector.xpath('//*[contains(@class, "pdp-block--details")]')
        details = {}
        current_section = "general"
        for el in details_block.xpath('.//*[self::h2 or self::li or self::p]'):
            text = clean_text(el.xpath(".//text()").getall())
            if not text:
                continue
            if el.root.tag == "h2":
                current_section = text
                details.setdefault(current_section, [])
            else:
                details.setdefault(current_section, []).append(text)

        why_love_it_block = selector.xpath('//*[contains(@class, "pdp-block--why_love_it_combined")]')
        why_love_it = {
            "title": clean_text(why_love_it_block.xpath('.//*[contains(@class, "why-love-it-combined__title")]//text()').getall()),
            "items": [
                clean_text(li.xpath(".//text()").getall(), sep="")
                for li in why_love_it_block.xpath('.//*[contains(@class, "why-love-it-combined__item")]')
            ],
            "description": clean_text(why_love_it_block.xpath('.//*[contains(@class, "why-love-it-combined__desc")]//text()').getall()) or None,
        }

        price_block = selector.xpath('//*[starts-with(@id, "ProductInfo-")]//*[contains(@class, "pdp-block--price_rating")]')
        compare_price_raw = clean_text(
            price_block.xpath('.//*[contains(@class, "price__sale")]//s[contains(@class, "price-item--regular")]//text()').getall()
        )
        regular_price_raw = clean_text(
            price_block.xpath('.//*[contains(@class, "price__regular")]//*[contains(@class, "price-item--regular")]//text()').getall()
        )
        selling_price_raw = clean_text(
            price_block.xpath('.//*[contains(@class, "price__sale")]//*[contains(@class, "price-item--sale")]//text()').getall()
        )
        compare_val = re.sub(r"[^\d.]", "", compare_price_raw)
        regular_val = re.sub(r"[^\d.]", "", regular_price_raw)
        selling_val = re.sub(r"[^\d.]", "", selling_price_raw)

        raw_price = compare_val if (compare_val and float(compare_val) > 0) else (regular_val or None)
        currency_symbol = re.sub(r"[\d.,\s]", "", selling_price_raw or regular_price_raw or compare_price_raw) or None
        currency_code = (product_json.get("offers") or {}).get("priceCurrency")
        price_info = {
            "raw_price": raw_price,
            "selling_price": selling_val or None,
            "currency_type": currency_code or currency_symbol,
            "currency_symbol": currency_symbol,
        }

        product_offers = product_json.get("offers") or {}
        if isinstance(product_offers, list):
            product_offers = product_offers[0] if product_offers else {}
        product_availability = product_offers.get("availability") or ""
        product_available = (
            "instock" in product_availability.lower()
            if product_availability
            else any(v["is_available"] for v in variants)
        )

        rating_breakdown = {}
        preloaded_match = re.search(
            r'var\s+preloadedReviews\s*=\s*JSON\.parse\("((?:\\.|[^"\\])*)"\)',
            res.text,
        )
        if preloaded_match:
            try:
                preloaded_json_str = json.loads(f'"{preloaded_match.group(1)}"')
                preloaded_data = json.loads(preloaded_json_str)
                raw_dist = (preloaded_data.get("bottomline") or {}).get("starDistribution") or {}
                rating_breakdown = {str(star): raw_dist.get(str(star), 0) for star in range(5, 0, -1)}
            except (json.JSONDecodeError, TypeError):
                pass

        return {
            "product_name": product_group_json.get("name") or product_json.get("name"),
            "available": product_available,
            "price": price_info,
            "rating": aggregate_rating.get("ratingValue"),
            "review": aggregate_rating.get("reviewCount"),
            "rating_breakdown": rating_breakdown,
            "description": product_json.get("description"),
            "images": images,
            "assurances": assurances,
            "care": care,
            "dimension_and_weight": dimension_and_weight,
            "details": details,
            "why_love_it": why_love_it,
            "breadcrumbs": breadcrumbs,
            "variants": variants,
        }

    except Exception as e:
        print("ERROR :", e)
        return {}


if __name__ == "__main__":
    result = main()
    print(json.dumps(result, indent=2, ensure_ascii=False))
