import { JsonLd } from "@/components/json-ld";
import { GITHUB_URL, LICENSE_URL, PRODUCTS, SITE_NAME, SITE_URL } from "@/lib/site";

/** Structured data for a product page: where it sits on the site and what the product is. */
export function ProductLd({ slug }: { slug: string }) {
  const product = PRODUCTS.find((p) => p.slug === slug);
  if (!product) throw new Error(`No product called ${slug} in lib/site.ts`);
  const url = `${SITE_URL}/products/${slug}`;
  return (
    <JsonLd
      data={{
        "@context": "https://schema.org",
        "@graph": [
          {
            "@type": "BreadcrumbList",
            itemListElement: [
              { "@type": "ListItem", position: 1, name: SITE_NAME, item: SITE_URL },
              { "@type": "ListItem", position: 2, name: product.name, item: url },
            ],
          },
          {
            "@type": "SoftwareApplication",
            name: `${SITE_NAME} ${product.name}`,
            description: product.description,
            url,
            applicationCategory: "DeveloperApplication",
            operatingSystem: "Docker, Kubernetes",
            license: LICENSE_URL,
            sameAs: GITHUB_URL,
            offers: { "@type": "Offer", price: "0", priceCurrency: "USD" },
          },
        ],
      }}
    />
  );
}
