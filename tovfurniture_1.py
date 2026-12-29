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

# response = requests.get('https://tovfurniture.com/products/moon-twin-bed',impersonate="chrome", params=params, headers=headers)

# with open("main_html.html","wb") as f:
#     f.write(response.content)

def clean_text(texts: list[str], sep: str = " ") -> str:
    """Join text fragments and normalize whitespace."""
    return re.sub(r"\s+", " ", sep.join(texts)).strip()


def extract_json_by_type(selector, schema_type) -> dict:
    """Find and return the first application/ld+json block matching @type == schema_type."""
    scripts = selector.xpath('//script[@type="application/ld+json"]/text()').getall()

    for script in scripts:
        try:
            data = json.loads(script.strip())
        except json.JSONDecodeError:
            continue

        if isinstance(data, dict) and data.get("@type") == schema_type:
            return data

    return None

def main() -> dict:
    try:
        res=Requests('https://tovfurniture.com/products/moon-twin-bed?variant=53188002611487')
        assert res.status_code == 200,"response is not 200 !!"
        # with open("main_html.html", "r", encoding="utf-8") as f:
        #     res = f.read()

        selector = Selector(text=res.text)
        product_json = extract_json_by_type(selector, "Product") or {}
        aggregate_rating = product_json.get("aggregateRating") or {}

        product_group_json = extract_json_by_type(selector, "ProductGroup") or {}
        variants = []
        for variant in product_group_json.get("hasVariant") or []:
            offers = variant.get("offers") or {}
            color = variant.get("color") or ""
            variant_name = (variant.get("name") or "").removesuffix(f" - {color}").strip() if color else variant.get("name")
            variants.append({
                "name": variant_name,
                "price": offers.get("price"),
                "currency": offers.get("priceCurrency"),
                "available": offers.get("availability"),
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

        dimension_and_weight = [
            clean_text(el.xpath(".//text()").getall())
            for el in selector.xpath('//*[contains(@class, "pdp-block--dimension_and_weight")]//*[self::h2 or self::p or self::li]')
        ]
        dimension_and_weight = [d for d in dimension_and_weight if d]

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
        }

        return {
            "product_name": product_group_json.get("name"),
            "rating": aggregate_rating.get("ratingValue"),
            "review": aggregate_rating.get("reviewCount"),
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
