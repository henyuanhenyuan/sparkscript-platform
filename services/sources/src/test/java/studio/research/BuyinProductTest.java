package studio.research;

import static org.junit.jupiter.api.Assertions.*;
import org.junit.jupiter.api.Test;

class BuyinProductTest {
    @Test void reuseOnlyACompatibleOfficialResolvedProduct() {
        String product = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=123";
        var task = SourceServer.JSON.createObjectNode().put("productUrl","https://v.douyin.com/test/");
        assertFalse(ProductCards.hasCompatibleResolvedProduct(task));
        assertTrue(ProductCards.hasCompatibleResolvedProduct(task.put("resolvedUrl", product)));
        assertTrue(ProductCards.hasCompatibleResolvedProduct(task.put("productUrl", "https://www.iesdouyin.com/share/video/456/")));
        assertFalse(ProductCards.hasCompatibleResolvedProduct(task.put("productUrl", "https://www.iesdouyin.com/share/account/456/")));
        assertFalse(ProductCards.hasCompatibleResolvedProduct(task.put("productUrl", product+"4")));
        assertFalse(ProductCards.hasCompatibleResolvedProduct(task.put("productUrl","https://shop.example.test/")));
        assertFalse(ProductCards.hasCompatibleResolvedProduct(task.put("productUrl",product).put("resolvedUrl","https://other.example.test/?id=123")));
    }
}
